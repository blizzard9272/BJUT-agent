"""Generate only synthetic files and exercise the standalone offline worker."""
import argparse, hashlib, json, os, subprocess, sys
from pathlib import Path

def main(output,worker):
    from docx import Document
    from openpyxl import Workbook
    import xlwt
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.lib.utils import ImageReader
    from PIL import Image,ImageDraw,ImageFont
    output.mkdir(parents=True,exist_ok=False);fixtures=output/'fixtures';fixtures.mkdir()
    text='Synthetic migration fee is 42 yuan. This is an isolated test, not a real campus notice. '
    (fixtures/'synthetic.txt').write_text(text,encoding='utf-8')
    (fixtures/'synthetic.md').write_text('# Synthetic test\n'+text,encoding='utf-8')
    (fixtures/'synthetic.html').write_text('<h1>Synthetic</h1><table><tr><th>Item</th><th>Fee</th></tr><tr><td>Migration</td><td>42</td></tr></table>',encoding='utf-8')
    d=Document();d.add_paragraph(text);t=d.add_table(rows=2,cols=2);t.cell(0,0).text='Fee';t.cell(1,0).text='42';d.save(fixtures/'synthetic.docx')
    w=Workbook();w.active.title='Synthetic';w.active.append(['Item','Fee']);w.active.append(['Migration',42]);w.save(fixtures/'synthetic.xlsx')
    x=xlwt.Workbook();s=x.add_sheet('Synthetic');s.write(0,0,'Fee');s.write(1,0,42);x.save(str(fixtures/'synthetic.xls'))
    im=Image.new('RGB',(1300,350),'white');draw=ImageDraw.Draw(im);font=ImageFont.truetype('C:/Windows/Fonts/arial.ttf',42);draw.text((30,50),'Synthetic migration fee 42 yuan',font=font,fill='black');im.save(fixtures/'synthetic.png');im.save(fixtures/'synthetic.jpg')
    c=Canvas(str(fixtures/'text.pdf'))
    for page in range(1,4):c.drawString(25,700,text+f' Physical page {page}.');c.showPage()
    c.save();c=Canvas(str(fixtures/'scan.pdf'));c.drawImage(ImageReader(im),20,500,width=560,height=150);c.showPage();c.save()
    (fixtures/'blank.png').write_bytes(b'')
    Image.new('RGB',(120,120),'white').save(fixtures/'blank.png')
    (fixtures/'over-limit.txt').write_bytes(b'x'*(5*1024*1024+1))
    import zipfile
    with zipfile.ZipFile(fixtures/'macro.docx','w') as z:
        z.writestr('word/document.xml','<x/>');z.writestr('word/vbaProject.bin',b'synthetic macro marker')
    reports=[]
    for file in fixtures.iterdir():
        result=subprocess.run([sys.executable,str(worker)],input=json.dumps({'path':str(file),'name':file.name,'output':str(output/'parsed'/file.stem)}).encode(),capture_output=True,timeout=180,env=dict(os.environ,PYTHONUTF8='1'))
        (output/(file.name+'.stderr.log')).write_bytes(result.stderr)
        value=json.loads(result.stdout);(output/(file.name+'.json')).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        guard={'over-limit.txt':'asset_file_size_limit','macro.docx':'asset_macro_document_rejected'}
        if file.name=='over-limit.txt':assert value.get('error') in {'asset_file_size_limit','asset_size_limit'},value
        elif file.name in guard:assert value.get('error')==guard[file.name],value
        elif file.name=='blank.png':assert not value.get('body') and value.get('status')=='needs_review',value
        else:
            assert '42' in value.get('body',''),(file.name,value)
            assert value['original_sha256']==hashlib.sha256(file.read_bytes()).hexdigest()
            assert all(block.get('locator') for block in value['blocks'])
            if file.name=='text.pdf':assert {b.get('page') for b in value['blocks']}=={1,2,3}
        reports.append({'file':file.name,'exit_code':result.returncode,'status':value.get('status'),'error':value.get('error'),'blocks':len(value.get('blocks',[])),'sha256':hashlib.sha256(file.read_bytes()).hexdigest()})
    reports.append({'file':'synthetic.doc','status':'blocked','reason':'Existing WSL distribution not running; no environment/service startup authorized. Actual DOC conversion not executed.'})
    (output/'result.json').write_text(json.dumps({'worker':str(worker),'formats':reports,'real_supplier_calls':0},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'checks':len(reports)-1,'doc':'blocked','passed':True}))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--worker',type=Path,required=True);a=p.parse_args();main(a.output.resolve(),a.worker.resolve())
