exec(open('tmp/pdfs/inspect_paper.py', encoding='utf-8').read().split('data = []')[0])
for i in [0,4,6,7,9]:
 print('\nPAGE',i+1)
 for b in doc[i].get_text('dict')['blocks']:
  if 'lines' in b:
   t=' '.join(''.join(s['text'] for s in l['spans']).strip() for l in b['lines'])
   print(tuple(round(x,2) for x in b['bbox']), sorted({round(s['size'],2) for l in b['lines'] for s in l['spans']}),t)
