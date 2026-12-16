import sys, re, io, json
from pathlib import Path
from collections import Counter
sys.stdout.reconfigure(encoding='utf-8')
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tmp/pdfdeps'))
import pymupdf as fitz
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph
from reportlab.lib.enums import TA_JUSTIFY
from xml.sax.saxutils import escape

SRC=ROOT/'output/pdf/AXIOM IEEE PAPER - Pages 3 and 4 Corrected.pdf'
OUT=ROOT/'output/pdf/AXIOM IEEE PAPER - IEEE Formatted.pdf'
src=fitz.open(SRC)
out=fitz.open()
for name,file in [('TNR','times.ttf'),('TNRB','timesbd.ttf'),('TNRI','timesi.ttf'),('TNRBI','timesbi.ttf')]:
 pdfmetrics.registerFont(TTFont(name,'C:/Windows/Fonts/'+file))
pdfmetrics.registerFontFamily('TNR',normal='TNR',bold='TNRB',italic='TNRI',boldItalic='TNRBI')
pdfmetrics.registerFontFamily('TNRB',normal='TNRB',bold='TNRB',italic='TNRBI',boldItalic='TNRBI')

def blocks(n): return [b for b in src[n].get_text('dict')['blocks'] if 'lines' in b]
def text(b):
 lines=[''.join(s['text'] for s in l['spans']).strip() for l in b['lines']]
 return re.sub(r'\s+',' ', ' '.join(lines)).strip()
def para(txt,font='TNRB',size=9,leading=10,indent=9):
 return Paragraph(txt,ParagraphStyle('p',fontName=font,fontSize=size,leading=leading,alignment=TA_JUSTIFY,firstLineIndent=indent,splitLongWords=False))
def draw_para(c,p,x,y,width=252):
 w,h=p.wrap(width,1000)
 p.drawOn(c,x,792-y-h)
 return y+h
def clip(page,n,box,target=None):
 box=fitz.Rect(box)
 page.show_pdf_page(fitz.Rect(target) if target else box,src,n,clip=box,keep_proportion=False)
def col(page,n,side,top=51,bottom=739,dy=0):
 x0,x1,dx0,dx1=(48,303.2,45,297) if side=='l' else (311.2,566,315,567)
 clip(page,n,(x0,top,x1,bottom),(dx0,top+dy,dx1,bottom+dy))
def wide(page,n,top,bottom):
 clip(page,n,(48,top,566,bottom),(45,top,567,bottom))
def overlay(page,buf):
 d=fitz.open(stream=buf.getvalue(),filetype='pdf'); page.show_pdf_page(page.rect,d,0)

for i in range(len(src)):
 p=out.new_page(width=612,height=792)
 if i==0:
  clip(p,i,(45,50,567,158),(43.8,50,565.8,158))
  col(p,i,'r',160)
  buf=io.BytesIO(); c=canvas.Canvas(buf,pagesize=(612,792))
  abstract=text(blocks(0)[7]).replace('change- impact','change-impact')
  abstract=escape(abstract).replace('Abstract—','<i>Abstract—</i>',1)
  y=draw_para(c,para(abstract),45,166)
  terms=escape(text(blocks(0)[8])).replace('Index Terms—','<i>Index Terms—</i>',1)
  y=draw_para(c,para(terms),45,y+2)
  intro_top=y+14
  delta=intro_top-444
  assert 712+delta<739,(y,delta)
  col(p,i,'l',444,716,delta)
  c.save(); overlay(p,buf)
  print('Abstract bottom / introduction shift', y,delta)
 elif i==2:
  for a,b in [(51,105),(318,739)]:
   col(p,i,'l',a,b); col(p,i,'r',a,b)
  wide(p,i,105,318)
 elif i==3:
  for a,b in [(51,160),(380,739)]:
   col(p,i,'l',a,b); col(p,i,'r',a,b)
  wide(p,i,160,380)
 elif i==4:
  col(p,i,'l')
  col(p,i,'r',51,309)
  buf=io.BytesIO();c=canvas.Canvas(buf,pagesize=(612,792))
  raw=next(text(b) for b in blocks(i) if text(b).startswith('1. Collect'))
  steps=re.split(r'(?<!\d)([1-8])\.\s*',raw)[1:]
  assert len(steps)==16,steps
  y=310
  for k in range(0,len(steps),2):
   q=para(escape(steps[k]+'. '+steps[k+1].strip()),'TNR',10,11,0)
   q.style.leftIndent=12; q.style.firstLineIndent=-12
   y=draw_para(c,q,324,y,width=234)+1
  delta=max(0,y+3-424)
  assert 696+delta<739,(y,delta)
  col(p,i,'r',424,739-delta,delta)
  c.save();overlay(p,buf)
  print('Numbered steps bottom / following shift',y,delta)
 elif i==6:
  for a,b in [(51,101),(255.2,739)]:
   col(p,i,'l',a,b);col(p,i,'r',a,b)
  wide(p,i,101,255.2)
  # Keep the original caption with its figure at the foot of the right column.
  clip(p,7,(48,51,303.2,83),(315,704,567,736))
 elif i==7:
  col(p,i,'l',102,739,-49)
  col(p,i,'r')
 elif i==9:
  lines=[l for b in blocks(i) for l in b['lines']]
  l11=next(l for l in lines if ''.join(s['text'] for s in l['spans']).strip().startswith('[11]'))
  split=l11['bbox'][1]-.35
  col(p,i,'l',51,split,3)
  clip(p,i,(48,split,303.2,708),(315,54,567,54+708-split))
  end=54+708-split
  clip(p,i,(311.2,51,566,144),(315,end+1,567,end+94))
  print('Final reference column bottoms',split+3,end+94)
 else:
  col(p,i,'l');col(p,i,'r')

out.set_metadata({'title':'AXIOM: An Auditable Static Code-Risk Pipeline with Call-Graph Impact Analysis','author':'Rakshak S; Rahul A S; Rahul Datta','subject':'IEEE conference formatting; original manuscript content preserved','creator':'IEEE formatting correction'})
out.save(OUT,garbage=4,deflate=True)
out.close()
final=fitz.open(OUT)
for i,p in enumerate(final):
 p.get_pixmap(matrix=fitz.Matrix(1.5,1.5)).save(ROOT/f'tmp/pdfs/formatted-page-{i+1}.png')

def chars(doc):
 return Counter(re.sub(r'\s+','', ''.join(p.get_text() for p in doc)))
a,b=chars(src),chars(final)
report={'pages':len(final),'missing_characters':dict(a-b),'extra_characters':dict(b-a)}
(ROOT/'tmp/pdfs/validation.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report,indent=2))
print(OUT)
