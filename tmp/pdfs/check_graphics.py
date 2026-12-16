exec(open('tmp/pdfs/format_paper.py',encoding='utf-8').read().split('for i in range(len(src)):')[0])
for d in src[6].get_drawings():
 if 250<d['rect'].y0<258: print(d['rect'],d['items'][:5])
