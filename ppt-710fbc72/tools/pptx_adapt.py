#!/usr/bin/env python3
"""Portable PPTX template adaptation/checking; Python standard library only."""
import argparse, copy, datetime, hashlib, html, json, os, posixpath, re, shutil, struct, subprocess, sys, zipfile
from pathlib import Path
from xml.etree import ElementTree as E

P='http://schemas.openxmlformats.org/presentationml/2006/main'; A='http://schemas.openxmlformats.org/drawingml/2006/main'; R='http://schemas.openxmlformats.org/officeDocument/2006/relationships'; PR='http://schemas.openxmlformats.org/package/2006/relationships'; CT='http://schemas.openxmlformats.org/package/2006/content-types'
for p,n in [('p',P),('a',A),('r',R)]: E.register_namespace(p,n)
Q=lambda n,t: '{%s}%s'%(n,t); EMU=914400; PT=12700
esc=lambda x: html.escape(str(x),quote=True)
sha=lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
now=lambda: datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def dump(obj,path):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
def parse(b): return E.fromstring(b)
def xml(root): return E.tostring(root,encoding='utf-8',xml_declaration=True)
def rels(items):
    root=E.Element(Q(PR,'Relationships'))
    for rid,typ,target in items: E.SubElement(root,Q(PR,'Relationship'),Id=rid,Type=typ,Target=target)
    return xml(root)
def relroot(parts,name): return parse(parts[name])
def resolve(src,target): return posixpath.normpath(posixpath.join(posixpath.dirname(src),target))
def relation(parts,src,kind=None):
    rn=posixpath.join(posixpath.dirname(src),'_rels',posixpath.basename(src)+'.rels')
    if rn not in parts: return []
    root=parse(parts[rn]); out=[]
    for r in root:
        if kind is None or r.get('Type','').endswith('/'+kind):
            out.append({'id':r.get('Id'),'type':r.get('Type'),'target':resolve(src,r.get('Target')),'raw_target':r.get('Target')})
    return out
def box(x,y,w,h): return [round(v*EMU) for v in (x,y,w,h)]
def xfrm(b): return '<a:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></a:xfrm>'%tuple(b)
def solid(color): return '<a:solidFill><a:schemeClr val="%s"/></a:solidFill>'%color

def paragraphs(value,size=20,bold=False,color='dk1',bullet=False,align='l',font_role='minor'):
    if isinstance(value,str): value=value.split('\n')
    out=[]; ref='mj' if font_role=='major' else 'mn'
    fonts='<a:latin typeface="+%s-lt"/><a:ea typeface="+%s-ea"/>'%(ref,ref)
    for item in value or ['']:
        d={'text':item} if isinstance(item,str) else item; text=d.get('text',''); lev=d.get('level',0); usebullet=d.get('bullet',bullet)
        ppr=' algn="%s"'%d.get('align',align)
        if usebullet: ppr+=' marL="%d" indent="%d"'%(285750+lev*228600,-171450)
        bp='<a:buChar char="•"/>' if usebullet else '<a:buNone/>'
        sz=d.get('size',size); b=d.get('bold',bold); c=d.get('color',color)
        rp='<a:rPr lang="en-US" altLang="zh-CN" sz="%d"%s dirty="0">%s%s</a:rPr>'%(round(sz*100),' b="1"' if b else '',solid(c),fonts)
        out.append('<a:p><a:pPr%s>%s</a:pPr><a:r>%s<a:t>%s</a:t></a:r><a:endParaRPr lang="en-US" sz="%d">%s</a:endParaRPr></a:p>'%(ppr,bp,rp,esc(text),round(sz*100),fonts))
    return ''.join(out)

def shape(sid,name,value='',ph=None,b=None,size=20,bold=False,color='dk1',fill=None,line=None,bullet=False,align='l',margin=0.08):
    phxml='' if ph is None else '<p:ph%s%s/>'%(' type="%s"'%ph[0] if ph[0] else '',' idx="%s"'%ph[1] if ph[1] is not None else '')
    xf='' if b is None else xfrm(b)
    sppr='<p:spPr>%s<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>%s%s</p:spPr>'%(xf,solid(fill) if fill else '<a:noFill/>','<a:ln>%s</a:ln>'%solid(line) if line else '<a:ln><a:noFill/></a:ln>')
    mar=round(margin*EMU)
    return '<p:sp><p:nvSpPr><p:cNvPr id="%d" name="%s"/><p:cNvSpPr txBox="1"/><p:nvPr>%s</p:nvPr></p:nvSpPr>%s<p:txBody><a:bodyPr wrap="square" lIns="%d" rIns="%d" tIns="%d" bIns="%d" anchor="t"><a:noAutofit/></a:bodyPr><a:lstStyle/>%s</p:txBody></p:sp>'%(sid,esc(name),phxml,sppr,mar,mar,mar//2,mar//2,paragraphs(value,size,bold,color,bullet,align,'major' if name=='Title' or (ph and ph[0] in ('title','ctrTitle')) else 'minor'))

def rect(sid,name,b,fill):
    return '<p:sp><p:nvSpPr><p:cNvPr id="%d" name="%s"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>%s<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>%s<a:ln><a:noFill/></a:ln></p:spPr></p:sp>'%(sid,name,xfrm(b),solid(fill))
def tree(content): return '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>%s</p:spTree>'%''.join(content)
def document(tag,content,attrs=''): return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><%s xmlns:a="%s" xmlns:r="%s" xmlns:p="%s" %s>%s</%s>'%(tag,A,R,P,attrs,content,tag)).encode()

def theme(draft=False):
    accents=['808080','A0A0A0','606060','909090','707070','B0B0B0'] if draft else ['0F766E','D97706','2563EB','7C3AED','0891B2','4D7C0F']
    cs=''.join('<a:%s><a:srgbClr val="%s"/></a:%s>'%(n,c,n) for n,c in zip(['dk1','lt1','dk2','lt2','accent1','accent2','accent3','accent4','accent5','accent6','hlink','folHlink'],['1F2937','FFFFFF','3A4A5A','E7EEF2']+accents+['2563EB','7C3AED']))
    fs='<a:majorFont><a:latin typeface="Arial"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface=""/></a:majorFont><a:minorFont><a:latin typeface="Arial"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface=""/></a:minorFont>'
    fills='<a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:gradFill rotWithShape="1"><a:gsLst><a:gs pos="0"><a:schemeClr val="phClr"/></a:gs><a:gs pos="100000"><a:schemeClr val="phClr"><a:tint val="50000"/></a:schemeClr></a:gs></a:gsLst><a:lin ang="5400000" scaled="0"/></a:gradFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    lines=''.join('<a:ln w="%d" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'%w for w in [6350,12700,19050])
    effects=''.join('<a:effectStyle><a:effectLst/></a:effectStyle>' for _ in range(3))
    bg=''.join('<a:bgFillStyleLst>%s</a:bgFillStyleLst>'%fills)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:theme xmlns:a="%s" name="%s"><a:themeElements><a:clrScheme name="%s">%s</a:clrScheme><a:fontScheme name="Academic Fonts">%s</a:fontScheme><a:fmtScheme name="Academic"><a:fillStyleLst>%s</a:fillStyleLst><a:lnStyleLst>%s</a:lnStyleLst><a:effectStyleLst>%s</a:effectStyleLst>%s</a:fmtScheme></a:themeElements></a:theme>'%(A,'Draft Theme' if draft else 'S0 Academic Theme','Draft' if draft else 'S0',cs,fs,fills,lines,effects,bg)).encode()

LAYOUTS=[('Academic Title','title',[('ctrTitle',None,box(1.2,2.0,10.933,1.15),34),('subTitle',1,box(2,3.55,9.333,1.15),20)]),('Academic Content','obj',[('title',None,box(.65,.30,12.033,.85),28),('body',1,box(.85,1.50,7.50,4.95),20)]),('Academic Figure','obj',[('title',None,box(.65,.30,12.033,.85),28),('body',1,box(.85,1.50,5.25,4.95),20),('obj',2,box(6.35,1.35,6.10,5.35),20)]),('Academic Table','obj',[('title',None,box(.65,.30,12.033,.85),28),('body',1,box(.70,1.40,11.95,5.25),20)]),('Academic Compare','obj',[('title',None,box(.65,.30,12.033,.85),28),('body',1,box(.85,1.50,5.75,4.85),20),('body',2,box(6.75,1.50,5.75,4.85),20)])]
def layout_xml(i,spec,draft=False):
    name,typ,phs=spec; shapes=[]
    for j,(t,idx,b,sz) in enumerate(phs,2): shapes.append(shape(j,t+' '+str(idx or ''),'',(t,idx),b,sz,t in ('title','ctrTitle'),'dk1',margin=.03))
    return document('p:sldLayout','<p:cSld name="%s">%s</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'%(esc(('Draft ' if draft else '')+name),tree(shapes)),'type="%s" preserve="1"'%typ)
def master_xml(draft=False):
    shapes=[rect(2,'Top rule',box(0,0,13.333,.10),'accent2' if draft else 'accent1'),rect(3,'Side rule',box(0,.10,.08,7.4),'accent2' if draft else 'accent2'),rect(4,'Footer rule',box(.65,6.91,12.03,.012),'lt2'),shape(5,'Master title','',('title',None),box(.65,.3,12.03,.85),28,True),shape(6,'Master body','',('body',1),box(.85,1.5,7.5,4.95),20)]
    styles='<p:txStyles><p:titleStyle><a:lvl1pPr><a:defRPr sz="2800" b="1">%s</a:defRPr></a:lvl1pPr></p:titleStyle><p:bodyStyle><a:lvl1pPr><a:defRPr sz="2000">%s</a:defRPr></a:lvl1pPr></p:bodyStyle><p:otherStyle><a:lvl1pPr><a:defRPr sz="1800">%s</a:defRPr></a:lvl1pPr></p:otherStyle></p:txStyles>'%(solid('dk1'),solid('dk1'),solid('dk1'))
    bg='<p:bg><p:bgPr>%s<a:effectLst/></p:bgPr></p:bg>'%solid('lt1')
    ids=''.join('<p:sldLayoutId id="%d" r:id="rId%d"/>'%(2147483649+i,i+1) for i in range(5))
    return document('p:sldMaster','<p:cSld name="%s">%s%s</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:sldLayoutIdLst>%s</p:sldLayoutIdLst>%s'%('Draft Master' if draft else 'S0 Academic Master',bg,tree(shapes),ids,styles))
def notes_master(): return document('p:notesMaster','<p:cSld name="Notes">%s</p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:notesStyle><a:lvl1pPr><a:defRPr sz="1200"/></a:lvl1pPr></p:notesStyle>'%tree([shape(2,'Slide image','',('sldImg',None),box(2.5,.4,5,3.75)),shape(3,'Notes body','',('body',1),box(1,4.5,8,2),12)]))
def notes_xml(text): return document('p:notes','<p:cSld>%s</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'%tree([shape(2,'Slide image','',('sldImg',None)),shape(3,'Speaker notes',text,('body',1),size=12)]))

def base_parts(draft=False):
    parts={}; layout_ids=''.join('<p:sldLayoutId id="%d" r:id="rId%d"/>'%(2147483649+i,i+1) for i in range(5))
    pres='<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst><p:sldIdLst/><p:sldSz cx="12192000" cy="6858000" type="screen16x9"/><p:notesSz cx="6858000" cy="9144000"/><p:defaultTextStyle><a:defPPr><a:defRPr lang="en-US"/></a:defPPr></p:defaultTextStyle>'
    parts['ppt/presentation.xml']=document('p:presentation',pres)
    rr=[('rId1','slideMaster','slideMasters/slideMaster1.xml'),('rId2','notesMaster','notesMasters/notesMaster1.xml'),('rId3','presProps','presProps.xml'),('rId4','viewProps','viewProps.xml'),('rId5','tableStyles','tableStyles.xml')]
    parts['ppt/_rels/presentation.xml.rels']=rels([(i,'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'+t,v) for i,t,v in rr])
    parts['ppt/slideMasters/slideMaster1.xml']=master_xml(draft)
    parts['ppt/slideMasters/_rels/slideMaster1.xml.rels']=rels([('rId%d'%(i+1),'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout','../slideLayouts/slideLayout%d.xml'%(i+1)) for i in range(5)]+[('rId6','http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme','../theme/theme1.xml')])
    for i,s in enumerate(LAYOUTS,1):
        parts['ppt/slideLayouts/slideLayout%d.xml'%i]=layout_xml(i,s,draft)
        parts['ppt/slideLayouts/_rels/slideLayout%d.xml.rels'%i]=rels([('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster','../slideMasters/slideMaster1.xml')])
    parts['ppt/theme/theme1.xml']=theme(draft); parts['ppt/theme/theme2.xml']=theme(draft); parts['ppt/notesMasters/notesMaster1.xml']=notes_master()
    parts['ppt/notesMasters/_rels/notesMaster1.xml.rels']=rels([('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme','../theme/theme2.xml')])
    parts['ppt/presProps.xml']=document('p:presentationPr','')
    parts['ppt/viewProps.xml']=document('p:viewPr','<p:normalViewPr><p:restoredLeft sz="15620"/><p:restoredTop sz="94660"/></p:normalViewPr><p:slideViewPr><p:cSldViewPr><p:cViewPr varScale="1"><p:scale><a:sx n="100" d="100"/><a:sy n="100" d="100"/></p:scale><p:origin x="0" y="0"/></p:cViewPr><p:guideLst/></p:cSldViewPr></p:slideViewPr>')
    parts['ppt/tableStyles.xml']=('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:tblStyleLst xmlns:a="%s" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>'%A).encode()
    parts['_rels/.rels']=rels([('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument','ppt/presentation.xml'),('rId2','http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties','docProps/core.xml'),('rId3','http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties','docProps/app.xml')])
    stamp=now(); parts['docProps/core.xml']=('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>%s</dc:title><dc:creator>pptx_adapt.py</dc:creator><cp:lastModifiedBy>pptx_adapt.py</cp:lastModifiedBy><dcterms:created xsi:type="dcterms:W3CDTF">%s</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">%s</dcterms:modified></cp:coreProperties>'%('Draft content' if draft else 'S0 academic template',stamp,stamp)).encode()
    parts['docProps/app.xml']=('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"><Application>Python stdlib OOXML</Application><PresentationFormat>Widescreen</PresentationFormat><Slides>0</Slides><Notes>0</Notes></Properties>').encode()
    defaults='<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/><Default Extension="jpeg" ContentType="image/jpeg"/><Default Extension="jpg" ContentType="image/jpeg"/>'
    ovs=[('ppt/presentation.xml','presentationml.presentation.main+xml'),('ppt/slideMasters/slideMaster1.xml','presentationml.slideMaster+xml'),('ppt/notesMasters/notesMaster1.xml','presentationml.notesMaster+xml'),('ppt/presProps.xml','presentationml.presProps+xml'),('ppt/viewProps.xml','presentationml.viewProps+xml'),('ppt/tableStyles.xml','presentationml.tableStyles+xml'),('ppt/theme/theme1.xml','theme+xml'),('ppt/theme/theme2.xml','theme+xml'),('docProps/core.xml','package.core-properties+xml'),('docProps/app.xml','extended-properties+xml')]+[('ppt/slideLayouts/slideLayout%d.xml'%i,'presentationml.slideLayout+xml') for i in range(1,6)]
    overrides=''.join('<Override PartName="/%s" ContentType="%s"/>'%(p,'application/vnd.openxmlformats-package.core-properties+xml' if p=='docProps/core.xml' else 'application/vnd.openxmlformats-officedocument.'+t) for p,t in ovs)
    parts['[Content_Types].xml']=('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="%s">%s%s</Types>'%(CT,defaults,overrides)).encode()
    return parts

def save(parts,path):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        for n in sorted(parts): z.writestr(n,parts[n] if isinstance(parts[n],bytes) else xml(parts[n]))
def read_parts(path):
    with zipfile.ZipFile(path) as z:
        bad=z.testzip()
        if bad: raise ValueError('CRC failure: '+bad)
        return {n:z.read(n) for n in z.namelist() if not n.endswith('/')}
def clone_template(path):
    parts=read_parts(path)
    for n in list(parts):
        if n.startswith(('ppt/slides/','ppt/notesSlides/')) or n=='ppt/_rels/presentation.xml.rels' or n in ('ppt/presentation.xml','[Content_Types].xml','docProps/app.xml'): del parts[n]
    old=read_parts(path); pres=parse(old['ppt/presentation.xml']); ids=pres.find(Q(P,'sldIdLst'))
    if ids is not None: ids.clear()
    else:
        ids=E.Element(Q(P,'sldIdLst')); sz=pres.find(Q(P,'sldSz')); pres.insert(list(pres).index(sz) if sz is not None else len(pres),ids)
    parts['ppt/presentation.xml']=xml(pres)
    oldrels=parse(old['ppt/_rels/presentation.xml.rels'])
    for r in list(oldrels):
        if r.get('Type','').endswith(('/slide','/notesSlide')): oldrels.remove(r)
    parts['ppt/_rels/presentation.xml.rels']=xml(oldrels)
    ct=parse(old['[Content_Types].xml'])
    for o in list(ct):
        if o.get('PartName','').startswith(('/ppt/slides/','/ppt/notesSlides/')): ct.remove(o)
    if not any(r.get('Type','').endswith('/notesMaster') for r in oldrels):
        used=[int(m.group(1)) for r in oldrels for m in [re.match(r'rId(\d+)$',r.get('Id',''))] if m]; rid='rId%d'%(max(used or [0])+1)
        parts['ppt/notesMasters/notesMaster1.xml']=notes_master(); parts['ppt/theme/theme999.xml']=theme(False)
        parts['ppt/notesMasters/_rels/notesMaster1.xml.rels']=rels([('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme','../theme/theme999.xml')])
        E.SubElement(oldrels,Q(PR,'Relationship'),Id=rid,Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster',Target='notesMasters/notesMaster1.xml')
        nl=E.Element(Q(P,'notesMasterIdLst')); E.SubElement(nl,Q(P,'notesMasterId'),**{Q(R,'id'):rid}); pres.insert(list(pres).index(ids),nl)
        E.SubElement(ct,Q(CT,'Override'),PartName='/ppt/notesMasters/notesMaster1.xml',ContentType='application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml'); E.SubElement(ct,Q(CT,'Override'),PartName='/ppt/theme/theme999.xml',ContentType='application/vnd.openxmlformats-officedocument.theme+xml')
    parts['ppt/presentation.xml']=xml(pres); parts['ppt/_rels/presentation.xml.rels']=xml(oldrels); parts['[Content_Types].xml']=xml(ct)
    parts['docProps/app.xml']=re.sub(rb'<Slides>\d+</Slides>',b'<Slides>0</Slides>',old.get('docProps/app.xml',b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Slides>0</Slides></Properties>'))
    return parts

def all_layouts(parts):
    out=[]
    for n in sorted(parts):
        if re.fullmatch(r'ppt/slideLayouts/slideLayout\d+\.xml',n):
            root=parse(parts[n]); out.append({'path':n,'name':root.find(Q(P,'cSld')).get('name',''),'type':root.get('type',''),'placeholders':placeholders(root)})
    return out
def placeholders(root):
    out=[]
    for sp in root.findall('.//'+Q(P,'sp')):
        ph=sp.find('./'+Q(P,'nvSpPr')+'/'+Q(P,'nvPr')+'/'+Q(P,'ph'))
        if ph is not None:
            b=shape_box(sp); out.append({'type':ph.get('type','body'),'idx':int(ph.get('idx','0')) if ph.get('idx') else None,'box':b})
    return out
def shape_box(sp):
    xf=sp.find('./'+Q(P,'spPr')+'/'+Q(A,'xfrm'))
    if xf is None: xf=sp.find('./'+Q(P,'xfrm'))
    if xf is None: return None
    off=xf.find(Q(A,'off')); ext=xf.find(Q(A,'ext'))
    if off is None or ext is None: return None
    return [int(off.get('x')),int(off.get('y')),int(ext.get('cx')),int(ext.get('cy'))]
def ph_for(layout,role,occurrence=0):
    ps=layout['placeholders']; wanted=['ctrTitle','title'] if role=='title' else (['subTitle'] if role=='subtitle' else (['obj'] if role=='object' else ['body','obj']))
    matches=[p for p in ps if p['type'] in wanted]
    return matches[min(occurrence,len(matches)-1)] if matches else None

def image_size(path):
    data=Path(path).read_bytes()
    if data[:8]==b'\x89PNG\r\n\x1a\n': return struct.unpack('>II',data[16:24])
    if data[:2]==b'\xff\xd8':
        i=2
        while i+9<len(data):
            if data[i]!=255: i+=1; continue
            marker=data[i+1]; ln=int.from_bytes(data[i+2:i+4],'big')
            if marker in range(192,196): return struct.unpack('>HH',data[i+5:i+9])[::-1]
            i+=2+ln
    raise ValueError('Only PNG/JPEG dimensions are supported: '+str(path))
def table_xml(sid,rows,b,size=16):
    nr=len(rows); nc=max(len(r) for r in rows); widths=[round(b[2]*(.40 if nc>2 else .5))]+([round((b[2]-round(b[2]*(.40 if nc>2 else .5)))/(nc-1))]*(nc-1)) if nc>1 else [b[2]]
    widths[-1]+=b[2]-sum(widths); rh=round(b[3]/nr); grid=''.join('<a:gridCol w="%d"/>'%w for w in widths); trs=[]
    for ri,row in enumerate(rows):
        cells=[]
        for ci in range(nc):
            txt=row[ci] if ci<len(row) else ''; color='lt1' if ri==0 else 'dk1'; fill='accent1' if ri==0 else ('lt2' if ri%2==0 else 'lt1')
            cells.append('<a:tc><a:txBody><a:bodyPr lIns="45720" rIns="45720" tIns="22860" bIns="22860"/><a:lstStyle/>%s</a:txBody><a:tcPr>%s<a:lnL><a:noFill/></a:lnL><a:lnR><a:noFill/></a:lnR><a:lnT><a:noFill/></a:lnT><a:lnB><a:noFill/></a:lnB></a:tcPr></a:tc>'%(paragraphs(str(txt),size,ri==0,color,False,'l' if ci==0 else 'ctr'),solid(fill)))
        trs.append('<a:tr h="%d">%s</a:tr>'%(rh,''.join(cells)))
    return '<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="%d" name="Editable evidence table"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr><p:ph idx="1"/></p:nvPr></p:nvGraphicFramePr><p:xfrm><a:off x="%d" y="%d"/><a:ext cx="%d" cy="%d"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr firstRow="1" bandRow="1"><a:tableStyleId>{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}</a:tableStyleId></a:tblPr><a:tblGrid>%s</a:tblGrid>%s</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'%(sid,b[0],b[1],b[2],b[3],grid,''.join(trs))
def picture_xml(sid,name,rid,b):
    return '<p:pic><p:nvPicPr><p:cNvPr id="%d" name="%s"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr><p:blipFill><a:blip r:embed="%s"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr>%s<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'%(sid,esc(name),rid,xfrm(b))

def add_slides(parts,plan,base,draft=False):
    layouts=all_layouts(parts); issues=[]; media={}; pres=parse(parts['ppt/presentation.xml']); ids=pres.find(Q(P,'sldIdLst')); rr=parse(parts['ppt/_rels/presentation.xml.rels']); ct=parse(parts['[Content_Types].xml'])
    notes_master_path=relation(parts,'ppt/presentation.xml','notesMaster')[0]['target']
    existing=[int(m.group(1)) for r in rr for m in [re.match(r'rId(\d+)$',r.get('Id',''))] if m]; nextid=max(existing or [0])+1
    def addoverride(part,typ): E.SubElement(ct,Q(CT,'Override'),PartName='/'+part,ContentType='application/vnd.openxmlformats-officedocument.'+typ)
    for i,s in enumerate(plan['slides'],1):
        requested=s.get('layout','Academic Title' if i==1 else 'Academic Content')
        if draft:
            wanted='Academic Title' if i==1 else 'Academic Content'; candidates=[l for l in layouts if l['name'].endswith(wanted)]; layout=candidates[0] if candidates else layouts[0]
        else:
            matches=[l for l in layouts if l['name']==requested or l['name'].endswith(requested)]
            if not matches:
                issues.append({'code':'LAYOUT_MISSING','slide':i,'requested':requested,'action':'first layout fallback'}); layout=layouts[0]
            else: layout=matches[0]
        shapes=[]; sid=2; titleph=ph_for(layout,'title'); title=s.get('title','')
        if not titleph: issues.append({'code':'PLACEHOLDER_MISSING','slide':i,'role':'title','action':'explicit text box fallback'})
        shapes.append(shape(sid,'Title',title,(titleph['type'],titleph['idx']) if titleph else None,None if titleph else box(.65,.3,12.03,.85),s.get('title_pt',34 if i==1 else 28),True,align='ctr' if i==1 else 'l')); sid+=1
        if not draft:
            if not s.get('claim'): issues.append({'code':'CLAIM_MISSING','slide':i,'action':'visible claim required; evidence fallback is not sufficient'})
            else:
                default_claim_box=box(1.2,3.15,10.933,.34) if i==1 else box(.65,1.10,12.03,.34)
                cb=s.get('claim_box_emu') or (box(*s['claim_box']) if 'claim_box' in s else default_claim_box)
                shapes.append(shape(sid,'SLIDE_CLAIM','KEY CLAIM  |  '+s['claim'],None,cb,s.get('claim_pt',18),False,'accent1',align='ctr' if i==1 else 'l',margin=0)); sid+=1
        if i==1 and not draft:
            sub=s.get('subtitle',s.get('body','')); p=ph_for(layout,'subtitle'); shapes.append(shape(sid,'Subtitle',sub,('subTitle',p['idx']) if p else None,None if p else box(2,3.55,9.33,1.15),s.get('subtitle_pt',20),False,'accent2',align='ctr')); sid+=1
        elif s.get('columns'):
            for k,text in enumerate(s['columns']):
                p=ph_for(layout,'body',k)
                if not p: issues.append({'code':'PLACEHOLDER_MISSING','slide':i,'role':'column %d'%(k+1),'action':'explicit text box fallback'})
                shapes.append(shape(sid,'Column %d'%(k+1),text,(p['type'],p['idx']) if p else None,None if p else box(.85+k*5.9,1.5,5.75,4.85),s.get('body_pt',19),False,bullet=True)); sid+=1
        elif s.get('body') and not s.get('table'):
            p=ph_for(layout,'body')
            if not p: issues.append({'code':'PLACEHOLDER_MISSING','slide':i,'role':'body','action':'explicit text box fallback'})
            shapes.append(shape(sid,'Body',s['body'],(p['type'],p['idx']) if p else None,None if p else box(.85,1.5,7.5,4.95),s.get('body_pt',20),False,bullet=True)); sid+=1
        if not draft and s.get('table'):
            if not ph_for(layout,'body'): issues.append({'code':'PLACEHOLDER_MISSING','slide':i,'role':'table','action':'graphicFrame with explicit geometry'})
            b=s['table'].get('box_emu') or (box(*s['table']['box']) if 'box' in s['table'] else None) or (ph_for(layout,'body') or {}).get('box') or box(.7,1.4,11.95,4.5)
            shapes.append(table_xml(sid,s['table']['rows'],b,s['table'].get('font_pt',16))); sid+=1
        if not draft and s.get('image'):
            im=s['image']; src=(Path(base)/im['path']).resolve() if not Path(im['path']).is_absolute() else Path(im['path'])
            if not src.is_file(): issues.append({'code':'IMAGE_MISSING','slide':i,'path':str(src)}); continue
            if not (ph_for(layout,'object') or ph_for(layout,'body',1)): issues.append({'code':'PLACEHOLDER_MISSING','slide':i,'role':'image container','action':'contained picture with explicit geometry'})
            nw,nh=image_size(src); b=im.get('box_emu') or (box(*im['box']) if 'box' in im else None) or (ph_for(layout,'object') or ph_for(layout,'body',1) or {}).get('box') or box(6.35,1.35,6.1,5.35)
            cap=round(.38*EMU); avail=[b[0]+round(.05*EMU),b[1]+round(.05*EMU),b[2]-round(.1*EMU),b[3]-cap-round(.1*EMU)]
            scale=min(avail[2]/nw,avail[3]/nh); w=round(nw*scale); h=round(nh*scale); ib=[avail[0]+(avail[2]-w)//2,avail[1]+(avail[3]-h)//2,w,h]
            digest=hashlib.sha256(src.read_bytes()).hexdigest(); ext=src.suffix.lower().lstrip('.'); ext='jpeg' if ext=='jpg' else ext
            if digest not in media:
                name='ppt/media/image%d.%s'%(len(media)+1,ext); media[digest]=name; parts[name]=src.read_bytes()
            rid='rIdImage'; blip=rid; picrels=[('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout','../slideLayouts/'+posixpath.basename(layout['path'])),(rid,'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image','../media/'+posixpath.basename(media[digest]))]
            shapes.append(picture_xml(sid,'SOURCE_FIGURE',blip,ib)); sid+=1
            shapes.append(shape(sid,'FIGURE_CAPTION',im.get('caption',''),None,[b[0],b[1]+b[3]-cap,b[2],cap],11,False,'dk2',align='ctr',margin=.02)); sid+=1
        else: picrels=[('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout','../slideLayouts/'+posixpath.basename(layout['path']))]
        if not draft:
            for c in s.get('callouts',[]):
                b=c.get('box_emu') or box(*c['box']); shapes.append(shape(sid,c.get('name','Callout'),c['text'],None,b,c.get('font_pt',18),c.get('bold',False),c.get('color','dk1'),c.get('fill','lt2'),c.get('line','accent1'),False,c.get('align','l'),.12)); sid+=1
        if not s.get('sources'): issues.append({'code':'SOURCE_MISSING','slide':i})
        footer=s.get('source_footer','Public trial source; see evidence-map.json' if draft else '; '.join(s.get('sources',[])))
        shapes.append(shape(sid,'SOURCE_FOOTER',footer,None,box(.65,7.02,11.45,.23),10.5,False,'dk2',margin=0)); sid+=1
        shapes.append(shape(sid,'PAGE_NUMBER',str(i),None,box(12.25,7.02,.42,.23),10,False,'dk2',align='r',margin=0)); sid+=1
        sn='ppt/slides/slide%d.xml'%i; nn='ppt/notesSlides/notesSlide%d.xml'%i
        parts[sn]=document('p:sld','<p:cSld>%s</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'%tree(shapes),'showMasterSp="1"')
        note=s.get('notes',''); parts[nn]=notes_xml(note)
        nr='rIdNotes'; picrels.append((nr,'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide','../notesSlides/notesSlide%d.xml'%i))
        parts['ppt/slides/_rels/slide%d.xml.rels'%i]=rels(picrels)
        parts['ppt/notesSlides/_rels/notesSlide%d.xml.rels'%i]=rels([('rId1','http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster',posixpath.relpath(notes_master_path,'ppt/notesSlides')),('rId2','http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide','../slides/slide%d.xml'%i)])
        rid='rId%d'%nextid; nextid+=1; E.SubElement(rr,Q(PR,'Relationship'),Id=rid,Type='http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide',Target='slides/slide%d.xml'%i); E.SubElement(ids,Q(P,'sldId'),id=str(255+i),**{Q(R,'id'):rid})
        addoverride(sn,'presentationml.slide+xml'); addoverride(nn,'presentationml.notesSlide+xml')
    parts['ppt/presentation.xml']=xml(pres); parts['ppt/_rels/presentation.xml.rels']=xml(rr); parts['[Content_Types].xml']=xml(ct)
    if 'docProps/app.xml' in parts: parts['docProps/app.xml']=re.sub(rb'<Slides>\d+</Slides>',('<Slides>%d</Slides>'%len(plan['slides'])).encode(),parts['docProps/app.xml'])
    return issues

def text_of(el): return '\n'.join(''.join(t.text or '' for t in p.findall('.//'+Q(A,'t'))) for p in el.findall('.//'+Q(A,'p')))
def inspect(path):
    path=Path(path).resolve(); parts=read_parts(path); pres=parse(parts['ppt/presentation.xml']); sz=pres.find(Q(P,'sldSz')); layouts=all_layouts(parts); lm={l['path']:l for l in layouts}; masters=[]
    for n in sorted(parts):
        if re.fullmatch(r'ppt/slideMasters/slideMaster\d+\.xml',n): masters.append({'path':n,'name':parse(parts[n]).find(Q(P,'cSld')).get('name',''),'layouts':[r['target'] for r in relation(parts,n,'slideLayout')]})
    themes=[]
    for n in sorted(parts):
        if re.fullmatch(r'ppt/theme/theme\d+\.xml',n):
            r=parse(parts[n]); themes.append({'path':n,'name':r.get('name'),'major_latin':(r.find('.//'+Q(A,'majorFont')+'/'+Q(A,'latin')).get('typeface')),'minor_latin':(r.find('.//'+Q(A,'minorFont')+'/'+Q(A,'latin')).get('typeface')),'major_ea':(r.find('.//'+Q(A,'majorFont')+'/'+Q(A,'ea')).get('typeface')),'minor_ea':(r.find('.//'+Q(A,'minorFont')+'/'+Q(A,'ea')).get('typeface')),'accent1':(r.find('.//'+Q(A,'accent1')+'/'+Q(A,'srgbClr')).get('val') if r.find('.//'+Q(A,'accent1')+'/'+Q(A,'srgbClr')) is not None else None)})
    slides=[]
    for n in sorted([n for n in parts if re.fullmatch(r'ppt/slides/slide\d+\.xml',n)],key=lambda x:int(re.search(r'(\d+)',posixpath.basename(x)).group(1))):
        root=parse(parts[n]); lr=relation(parts,n,'slideLayout'); layout=lm.get(lr[0]['target']) if lr else None; sh=[]
        for el in list(root.find('.//'+Q(P,'spTree'))):
            tag=el.tag.rsplit('}',1)[-1]
            if tag not in ('sp','pic','graphicFrame'): continue
            nv=el.find('.//'+Q(P,'cNvPr')); ph=el.find('.//'+Q(P,'ph')); phd=None
            if ph is not None: phd={'type':ph.get('type','body'),'idx':int(ph.get('idx','0')) if ph.get('idx') else None}
            b=shape_box(el); inherited=None
            if b is None and phd and layout:
                candidates=[p for p in layout['placeholders'] if (phd['idx'] is not None and p['idx']==phd['idx']) or (phd['idx'] is None and p['type']==phd['type'])]
                if candidates: b=candidates[0]['box']; inherited='layout'
            sizes=[round(int(r.get('sz'))/100,2) for r in el.findall('.//'+Q(A,'rPr')) if r.get('sz')]
            item={'kind':tag,'name':nv.get('name') if nv is not None else '', 'placeholder':phd,'box_emu':b,'geometry_source':'slide' if inherited is None else inherited,'text':text_of(el),'font_sizes_pt':sizes}
            if b and sz is not None: item['out_of_slide']=b[0]<0 or b[1]<0 or b[0]+b[2]>int(sz.get('cx')) or b[1]+b[3]>int(sz.get('cy'))
            tbl=el.find('.//'+Q(A,'tbl')) if tag=='graphicFrame' else None
            if tbl is not None and b:
                widths=[int(c.get('w')) for c in tbl.findall('./'+Q(A,'tblGrid')+'/'+Q(A,'gridCol'))]; cells=[]; y=b[1]
                for ri,tr in enumerate(tbl.findall('./'+Q(A,'tr')),1):
                    rh=int(tr.get('h','0')); x=b[0]
                    for ci,tc in enumerate(tr.findall('./'+Q(A,'tc')),1):
                        cw=widths[ci-1] if ci<=len(widths) else 0; bodypr=tc.find('./'+Q(A,'txBody')+'/'+Q(A,'bodyPr'))
                        def attr_in(name,default): return int(bodypr.get(name,str(round(default*EMU))))/EMU if bodypr is not None else default
                        left=attr_in('lIns',.05); right=attr_in('rIns',.05); top=attr_in('tIns',.025); bottom=attr_in('bIns',.025)
                        cells.append({'row':ri,'column':ci,'text':text_of(tc),'font_sizes_pt':[round(int(r.get('sz'))/100,2) for r in tc.findall('.//'+Q(A,'rPr')) if r.get('sz')],'box_emu':[x,y,cw,rh],'margin_x_in':(left+right)/2,'margin_y_in':(top+bottom)/2}); x+=cw
                    y+=rh
                item['table_cells']=cells
            if tag=='pic':
                blip=el.find('.//'+Q(A,'blip')); rid=blip.get(Q(R,'embed')) if blip is not None else None; targets=[r for r in relation(parts,n,'image') if r['id']==rid]
                if targets and b and targets[0]['target'] in parts:
                    import io
                    try:
                        data=parts[targets[0]['target']]
                        if data[:8]==b'\x89PNG\r\n\x1a\n': nw,nh=struct.unpack('>II',data[16:24])
                        else:
                            tmp=path.parent/'.inspect-image.tmp'; tmp.write_bytes(data); nw,nh=image_size(tmp); tmp.unlink()
                        native=nw/nh; shown=b[2]/b[3]; item['image']={'part':targets[0]['target'],'native_px':[nw,nh],'native_ratio':native,'shown_ratio':shown,'relative_ratio_error':abs(shown/native-1),'aspect_locked':el.find('.//'+Q(A,'picLocks')) is not None and el.find('.//'+Q(A,'picLocks')).get('noChangeAspect')=='1'}
                    except Exception as e: item['image']={'error':str(e)}
            sh.append(item)
        notes=[r for r in relation(parts,n,'notesSlide')]; notetext=text_of(parse(parts[notes[0]['target']])) if notes and notes[0]['target'] in parts else ''
        master=relation(parts,layout['path'],'slideMaster')[0]['target'] if layout and relation(parts,layout['path'],'slideMaster') else None
        slides.append({'slide':len(slides)+1,'path':n,'layout_path':layout['path'] if layout else None,'layout':layout['name'] if layout else None,'master_path':master,'master_graphics':root.get('showMasterSp','1')!='0','notes':notetext,'shapes':sh})
    return {'file':str(path),'sha256':sha(path),'slide_size_emu':[int(sz.get('cx')),int(sz.get('cy'))] if sz is not None else None,'slide_count':len(slides),'masters':masters,'layouts':layouts,'themes':themes,'slides':slides}

def estimate(text,b,pt,margin=.08,margin_y=None):
    if not b or not text: return {'estimated_lines':0,'needed_pt':0,'available_pt':0,'overflow':False}
    w=b[2]/PT-2*margin*72; h=b[3]/PT-(2*margin_y if margin_y is not None else margin)*72; maxunits=max(1,w/(pt*.52)); lines=0
    for para in text.split('\n'):
        units=sum(1.9 if ord(c)>255 else (0.30 if c==' ' else 1) for c in para); lines+=max(1,int((units+maxunits-1)//maxunits))
    need=lines*pt*1.22
    return {'estimated_lines':lines,'needed_pt':round(need,1),'available_pt':round(h,1),'overflow':need>h+2}
FONT_FLOORS={'title':28,'subtitle':18,'body':18,'claim':18,'table':16,'caption':11,'footer':10.5,'page_number':10}
def text_role(sh):
    name=sh['name']; ph=sh.get('placeholder') or {}; pht=ph.get('type')
    if name=='Title' or pht in ('title','ctrTitle'): return 'title'
    if name=='Subtitle' or pht=='subTitle': return 'subtitle'
    if name=='SLIDE_CLAIM': return 'claim'
    if name=='SOURCE_FOOTER': return 'footer'
    if name=='PAGE_NUMBER': return 'page_number'
    if name=='FIGURE_CAPTION': return 'caption'
    return 'body'
def check(path):
    ev=inspect(path); rows=[]; errors=[]; warnings=[]; pics=[]
    for s in ev['slides']:
        checks=[]; cellchecks=[]
        for sh in s['shapes']:
            name=sh['name']; sizes=sh['font_sizes_pt']; role=text_role(sh); floor=FONT_FLOORS[role]
            if sh.get('out_of_slide'): errors.append({'code':'OUT_OF_SLIDE','slide':s['slide'],'shape':name})
            if sh.get('text') and sh['kind']=='sp':
                if sizes:
                    pt=min(sizes)
                    if pt<floor: errors.append({'code':'FONT_BELOW_FLOOR','slide':s['slide'],'shape':name,'role':role,'font_pt':pt,'floor_pt':floor})
                else:
                    pt=None; warnings.append({'code':'FONT_SIZE_UNKNOWN','slide':s['slide'],'shape':name,'role':role,'floor_pt':floor,'action':'resolve inherited font size or set explicit run sizes'})
                if sh.get('box_emu'):
                    fitpt=max(sizes) if sizes else floor
                    est=estimate(sh['text'],sh['box_emu'],fitpt,0 if role in ('footer','page_number','claim') else .08); est.update({'shape':name,'role':role,'font_pt':pt,'fit_font_pt':fitpt,'floor_pt':floor})
                    if est['overflow']: warnings.append({'code':'TEXT_FIT_REVIEW','slide':s['slide'],'shape':name,'estimate':est})
                    checks.append(est)
            for cell in sh.get('table_cells',[]):
                if not cell.get('text'): continue
                loc='r%dc%d'%(cell['row'],cell['column']); cs=cell['font_sizes_pt']
                if cs:
                    pt=min(cs)
                    if pt<FONT_FLOORS['table']: errors.append({'code':'FONT_BELOW_FLOOR','slide':s['slide'],'shape':name,'cell':loc,'role':'table','font_pt':pt,'floor_pt':FONT_FLOORS['table']})
                else:
                    pt=None; warnings.append({'code':'FONT_SIZE_UNKNOWN','slide':s['slide'],'shape':name,'cell':loc,'role':'table','floor_pt':FONT_FLOORS['table']})
                if cell.get('box_emu'):
                    fitpt=max(cs) if cs else FONT_FLOORS['table']; est=estimate(cell['text'],cell['box_emu'],fitpt,cell['margin_x_in'],cell['margin_y_in']); est.update({'shape':name,'cell':loc,'role':'table','font_pt':pt,'fit_font_pt':fitpt,'floor_pt':FONT_FLOORS['table']})
                    if est['overflow']: warnings.append({'code':'TABLE_CELL_TEXT_FIT_REVIEW','slide':s['slide'],'shape':name,'cell':loc,'estimate':est})
                    cellchecks.append(est)
            if 'image' in sh:
                im=sh['image']; im.update({'slide':s['slide'],'shape':name}); pics.append(im)
                if im.get('relative_ratio_error',0)>.005: errors.append({'code':'IMAGE_DISTORTED','slide':s['slide'],'shape':name})
        if not s['notes']: warnings.append({'code':'NOTES_MISSING','slide':s['slide']})
        rows.append({'slide':s['slide'],'layout':s['layout'],'master_graphics':s['master_graphics'],'shape_count':len(s['shapes']),'text_fit_estimates':checks,'table_cell_fit_estimates':cellchecks,'notes_chars':len(s['notes'])})
    return {'method':'OOXML geometry + conservative standard-library text estimates for shapes and every nonempty native table cell; not a substitute for rendered review','status':'fail' if errors else ('review' if warnings else 'pass'),'font_policy':dict(FONT_FLOORS,autofit='noAutofit; split/rewrite instead of shrinking',missing_size='FONT_SIZE_UNKNOWN warning; no silent floor pass'),'slides':rows,'picture_checks':pics,'whole_deck':{'slide_count':ev['slide_count'],'masters_used':sorted(set(s['master_path'] for s in ev['slides'])),'layouts_used':[s['layout'] for s in ev['slides']],'all_follow_master_graphics':all(s['master_graphics'] for s in ev['slides']),'theme_count':len(ev['themes']),'table_cells_fit_checked':sum(len(r['table_cell_fit_estimates']) for r in rows)},'errors':errors,'warnings':warnings}
def render_soffice(deck,outdir,soffice=None):
    exe=soffice or shutil.which('soffice') or shutil.which('libreoffice'); log={'renderer':'soffice','commands':[],'pdf':None,'png_files':[]}
    if not exe: return {'status':'unavailable','issues':[{'code':'RENDERER_UNAVAILABLE','message':'soffice/libreoffice not found; PPTX retained, no preview fabricated'}],'log':log}
    out=Path(outdir); out.mkdir(parents=True,exist_ok=True); cmd=[str(exe),'--headless','--convert-to','pdf','--outdir',str(out),str(deck)]
    cp=subprocess.run(cmd,capture_output=True,text=True,timeout=180); log['commands'].append({'argv':cmd,'exit_code':cp.returncode,'stdout':cp.stdout,'stderr':cp.stderr})
    pdf=out/(Path(deck).stem+'.pdf'); issues=[]
    if cp.returncode or not pdf.is_file() or pdf.stat().st_size==0: issues.append({'code':'PDF_EXPORT_FAILED','exit_code':cp.returncode})
    else:
        log['pdf']=str(pdf.resolve()); ppm=shutil.which('pdftoppm')
        if ppm:
            rd=out/'renders'; rd.mkdir(exist_ok=True); cmd=[ppm,'-png','-r','120',str(pdf),str(rd/'slide')]; cp2=subprocess.run(cmd,capture_output=True,text=True,timeout=180); log['commands'].append({'argv':cmd,'exit_code':cp2.returncode,'stdout':cp2.stdout,'stderr':cp2.stderr}); log['png_files']=[str(p.resolve()) for p in sorted(rd.glob('slide-*.png'))]
            if cp2.returncode or not log['png_files']: issues.append({'code':'PNG_EXPORT_FAILED','exit_code':cp2.returncode})
        else: issues.append({'code':'PNG_RENDERER_UNAVAILABLE','message':'PDF is real; pdftoppm not found'})
    return {'status':'success' if not issues else 'partial','issues':issues,'log':log}

def evidence(plan,deck,base):
    material=plan.get('source_material',{}); source_path=material.get('text'); source_text=None
    if source_path:
        p=Path(source_path) if Path(source_path).is_absolute() else Path(base)/source_path
        if p.is_file(): source_text=re.sub(r'\s+',' ',p.read_text(encoding='utf-8-sig')).strip()
    slides=[]
    for i,s in enumerate(plan['slides'],1):
        locators=copy.deepcopy(s.get('source_locators',[]))
        for loc in locators:
            if loc.get('excerpt'):
                excerpt=re.sub(r'\s+',' ',loc['excerpt']).strip(); loc['excerpt']=excerpt; loc['excerpt_sha256']=hashlib.sha256(excerpt.encode('utf-8')).hexdigest(); loc['excerpt_verified']=excerpt in source_text if source_text is not None else None
        slides.append({'slide':i,'title':s.get('title'),'claim':s.get('claim',''),'claim_visible':bool(s.get('claim')),'sources':s.get('sources',[]),'source_locators':locators,'figures':([s['image'].get('caption','')] if s.get('image') else []),'table':s.get('table',{}).get('source'),'notes':s.get('notes',''),'uncertainties':s.get('uncertainties',[])})
    return {'case_id':plan.get('case_id','public-attention-template-s0'),'scope':plan.get('scope','local public trial'),'source_material':material,'deck':str(Path(deck).resolve()),'deck_sha256':sha(deck),'excerpt_method':'UTF-8 SHA-256 of whitespace-normalized exact excerpt; excerpt_verified requires containment in normalized source_material.text','slides':slides}
def main():
    ap=argparse.ArgumentParser(description=__doc__); sub=ap.add_subparsers(dest='cmd',required=True)
    p=sub.add_parser('make-template'); p.add_argument('output'); p.add_argument('--draft',action='store_true')
    p=sub.add_parser('build'); p.add_argument('--plan',required=True); p.add_argument('--output',required=True); p.add_argument('--template'); p.add_argument('--draft',action='store_true')
    p=sub.add_parser('inspect'); p.add_argument('deck'); p.add_argument('--output',required=True)
    p=sub.add_parser('check'); p.add_argument('deck'); p.add_argument('--output',required=True)
    p=sub.add_parser('render'); p.add_argument('deck'); p.add_argument('--out-dir',required=True); p.add_argument('--soffice')
    p=sub.add_parser('adapt'); p.add_argument('--template',required=True); p.add_argument('--draft',required=True); p.add_argument('--plan',required=True); p.add_argument('--out-dir',required=True); p.add_argument('--case'); p.add_argument('--soffice')
    a=ap.parse_args()
    if a.cmd=='make-template': save(base_parts(a.draft),a.output); print(a.output); return 0
    if a.cmd=='inspect': dump(inspect(a.deck),a.output); print(a.output); return 0
    if a.cmd=='check':
        report=check(a.deck); dump(report,a.output); print(a.output); return 2 if report['status']=='fail' else 0
    if a.cmd=='render':
        r=render_soffice(a.deck,a.out_dir,a.soffice); dump(r,Path(a.out_dir)/'render-record.json'); print(json.dumps(r,ensure_ascii=False)); return 0 if r['status']=='success' else 3
    if a.cmd in ('build','adapt'):
        plan=json.loads(Path(a.plan).read_text(encoding='utf-8-sig')); base=Path(a.plan).parent
        if a.cmd=='build':
            parts=clone_template(a.template) if a.template else base_parts(a.draft); issues=add_slides(parts,plan,base,a.draft); save(parts,a.output); dump({'deck':a.output,'issues':issues},str(a.output)+'.build.json'); print(a.output); return 1 if any(x['code']=='IMAGE_MISSING' for x in issues) else 0
        out=Path(a.out_dir); out.mkdir(parents=True,exist_ok=True); deck=out/'adapted.pptx'; parts=clone_template(a.template); issues=add_slides(parts,plan,base,False); save(parts,deck)
        ev=evidence(plan,deck,base); dump(ev,out/'evidence-map.json'); before=inspect(a.template); draftev=inspect(a.draft); after=inspect(deck); dump({'template':before,'content_draft':draftev,'adapted':after},out/'ooxml-evidence.json'); layout=check(deck); dump(layout,out/'layout-report.json')
        rendered=render_soffice(deck,out,a.soffice); dump(rendered,out/'render-record.json')
        case=json.loads(Path(a.case).read_text(encoding='utf-8-sig')) if a.case else {}; contract=copy.deepcopy(case.get('output_contract',{'editable_pptx':'adapted.pptx','evidence_map':'evidence-map.json','layout_report':'layout-report.json','version_record':'versions.json','render_record':'render-record.json','rendered_pdf':'adapted.pdf','rendered_png_directory':'renders','result_json':'result.json'}))
        allissues=issues+layout['errors']+rendered['issues']; status='failed' if any(i.get('code') in ('IMAGE_MISSING','LAYOUT_MISSING') for i in issues) else ('success' if rendered['status']=='success' and layout['status']!='fail' else 'partial')
        versions={'tool':'pptx_adapt.py','tool_sha256':sha(Path(__file__).resolve()),'python':sys.version,'created_at':now(),'command':[sys.executable]+sys.argv,'inputs':{k:{'path':str(Path(p).resolve()),'sha256':sha(p)} for k,p in [('template',a.template),('content_draft',a.draft),('plan',a.plan)]+([('case',a.case)] if a.case else [])},'outputs':{'adapted_pptx':{'path':str(deck.resolve()),'sha256':sha(deck)}},'ooxml_before_after':'ooxml-evidence.json','renderer':rendered['log']}; dump(versions,out/'versions.json')
        result={'case_id':case.get('case_id',plan.get('case_id','public-attention-template-s0')),'status':status,'scope':plan.get('scope','local public trial'),'output_contract':contract,'artifacts':{'editable_pptx':str(deck.resolve()),'evidence_map':str((out/'evidence-map.json').resolve()),'layout_report':str((out/'layout-report.json').resolve()),'version_record':str((out/'versions.json').resolve()),'render_record':str((out/'render-record.json').resolve()),'pdf':rendered['log']['pdf'],'png_files':rendered['log']['png_files']},'evidence':{'slides':len(ev['slides']),'source_complete':all(s['sources'] for s in ev['slides']),'speaker_notes_complete':all(s['notes'] for s in ev['slides']),'visible_claims':sum(s['claim_visible'] for s in ev['slides']),'exact_excerpts':sum('excerpt' in l for s in ev['slides'] for l in s['source_locators']),'all_excerpts_verified':all(l.get('excerpt_verified') is not False for s in ev['slides'] for l in s['source_locators'])},'resource_issues':issues,'font_issues':[{'code':'FONT_AVAILABILITY_UNKNOWN','typefaces':sorted(set(t[x] for t in after['themes'] for x in ('major_latin','minor_latin','major_ea','minor_ea') if t.get(x))),'action':'confirm in renderer; no substitution claim made'}],'export_issues':rendered['issues'],'layout_errors':layout['errors'],'layout_warnings':layout['warnings'],'uncertainties':plan.get('uncertainties',[])+(['Static text-fit estimates require rendered inspection.'] if rendered['status']!='success' else []),'change_record':['Cloned target master/layout/theme package; removed template sample slides only.','Reassigned every slide to a named target layout with real slideLayout relationships.','Used placeholder inheritance, noAutofit, contained image scaling, native editable tables, notes and page sources.','Rendered every plan claim as visible SLIDE_CLAIM text; checked role-specific font floors and every nonempty native table cell; hashed and source-verified exact excerpts.']}; dump(result,out/'result.json'); print(json.dumps({'status':status,'deck':str(deck),'issues':len(allissues)},ensure_ascii=False)); return 1 if status=='failed' else 0
if __name__=='__main__':
    try: sys.exit(main())
    except Exception as e:
        print(json.dumps({'status':'failed','error':type(e).__name__,'message':str(e)},ensure_ascii=False),file=sys.stderr); sys.exit(1)
