"""Five fully synthetic notices; no campus source, login or external requests."""
import json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'backend'),str(ROOT/'tools'),str(ROOT/'work/M5.4/tools')]
from p1_database import write_json
from data_domains import space_context
from file_import import FileImportService

OUT=Path(__file__).parent
NOTICE='【模拟通知】非学校实际政策；全部名称、日期、地点和编号均为合成测试内容。'
SPECS=[('校发通知','紫藤','txt','紫藤登记地点为紫藤楼二层，核验编号SIM3101。仅本人到场，不接受他人代办。'),
       ('会议通知','银杏','md','银杏会议地点为银杏楼三层，核验编号SIM3102。会议仅用于模拟测试。'),
       ('院部处通告','青竹','txt','青竹资料核验地点为青竹楼一层，核验编号SIM3103。适用对象为模拟材料学院测试小组。'),
       ('教学通告','白鹭','md','白鹭课程测试地点为白鹭楼四层，核验编号SIM3104。适用对象为模拟计算机学院测试小组。'),
       ('公示公告','海棠','pdf','海棠公示核验地点为海棠楼五层，核验编号SIM3105。此页是原件物理第3页。')]


def main():
    target=Path(json.loads((OUT/'targets.json').read_text('utf-8'))['internal'])
    samples=OUT/'samples';samples.mkdir(exist_ok=True)
    records=[]
    with space_context(target):
        files=FileImportService(target)
        for category,topic,extension,fact in SPECS:
            title=f'【模拟通知】{category}：{topic}测试'
            body=NOTICE+'\n\n'+title+'\n\n'+fact+'\n\n模拟发布日期：2026-10-19；发布单位：合成测试组。'
            if extension=='pdf':
                from reportlab.pdfgen import canvas
                from reportlab.pdfbase import pdfmetrics
                from reportlab.pdfbase.cidfonts import UnicodeCIDFont
                pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
                p=samples/(title+'.pdf');cv=canvas.Canvas(str(p))
                for index,lines in enumerate([[NOTICE,title,'此为物理第1页，仅用于模拟定位。'],[],[NOTICE,title,fact]],1):
                    cv.setFont('STSong-Light',12)
                    for j,line in enumerate(lines):
                        for k,start in enumerate(range(0,len(line),34)):
                            cv.drawString(40,790-j*80-k*20,line[start:start+34])
                    cv.showPage()
                cv.save();raw=p.read_bytes()
            else:
                p=samples/(title+'.'+extension);raw=body.encode('utf-8');p.write_bytes(raw)
            preview=files.preview(p.name,raw,title)
            result=files.confirm(preview['preview_id'])
            records.append({'category':category,'topic':topic,'path':str(p),'title':title,
                'document_id':result['document_id'],'status':result['status'],'file_sha256':preview['file_sha256'],
                'page_numbers':[x['page_number'] for x in preview.get('pages') or []]})
    write_json(OUT/'simulated-manifest.json',records)
    print(json.dumps(records,ensure_ascii=False))


if __name__=='__main__':main()
