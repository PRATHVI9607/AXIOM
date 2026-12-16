import sys, json
sys.stdout.reconfigure(encoding='utf-8')
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pdfdeps'))
import pymupdf as fitz
root = Path(__file__).resolve().parents[2]
src = root / 'output/pdf/AXIOM IEEE PAPER - Pages 3 and 4 Corrected.pdf'
doc = fitz.open(src)
print('METADATA', doc.metadata)
data = []
for i, page in enumerate(doc):
    d = page.get_text('dict')
    data.append(d)
    print('PAGE', i+1, page.rect, 'FONTS', page.get_fonts())
    text = page.get_text(sort=True)
    (root / f'tmp/pdfs/source-page-{i+1}.txt').write_text(text, encoding='utf-8')
    page.get_pixmap(matrix=fitz.Matrix(1.3,1.3)).save(root / f'tmp/pdfs/source-page-{i+1}.png')
    print(text)
(root / 'tmp/pdfs/source-layout.json').write_text(json.dumps(data, default=lambda x: '<binary>', indent=2), encoding='utf-8')
