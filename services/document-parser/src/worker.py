"""Offline file -> positioned evidence blocks. Executed in the asset worker environment."""
from __future__ import annotations

from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
from io import BytesIO
import json
import os
import re
import socket
import subprocess
import sys
import warnings
import zipfile

VERSION = 'p33-assets-2-cloud-ocr'
MAX_BYTES = 5 * 1024 * 1024
MAX_CHARS = 100000
MAX_PIXELS = 24_000_000
EXTENSIONS = {'.pdf','.doc','.docx','.xls','.xlsx','.jpg','.jpeg','.png','.webp','.gif','.html','.txt','.md'}
MEDIA_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP', 'GIF'}
OLE = bytes.fromhex('d0cf11e0a1b11ae1')


def clean(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', str('' if value is None else value)).strip()


def table_text(rows):
    if not rows:
        return ''
    width = max(map(len, rows))
    rows = [[clean(value).replace('|','\\|').replace('\n',' / ') for value in row] + ['']*(width-len(row)) for row in rows]
    return '\n'.join(['| '+' | '.join(rows[0])+' |','| '+' | '.join(['---']*width)+' |',
                      *['| '+' | '.join(row)+' |' for row in rows[1:]]])


class Parser:
    def __init__(self, output: Path, *, ocr_provider='bailian'):
        self.output = Path(output).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.blocks = []
        self.warnings = []
        self.engine = None
        self.artifacts = []
        self.ocr_provider = ocr_provider

    def add(self, kind, text, locator, **metadata):
        text = clean(text)
        if not text:
            return
        if sum(len(block['text']) for block in self.blocks)+len(text) > MAX_CHARS:
            raise ValueError('asset_text_limit')
        self.blocks.append({'id':f'b{len(self.blocks)+1:04d}', 'kind':kind, 'text':text,
                            'locator':locator, 'trusted':True, **metadata})

    def table(self, rows, locator, *, cells=None, **metadata):
        if not rows or not any(any(clean(cell) for cell in row) for row in rows):
            return
        if len(rows)>5000 or max(map(len,rows),default=0)>100:
            raise ValueError('asset_table_limit')
        # Keep a complete small table; larger tables repeat the header per row group.
        for start in range(0, len(rows), 20):
            stop = min(start+20,len(rows))
            part = rows[start:stop] if start==0 else [rows[0],*rows[start:stop]]
            selected_cells = []
            if cells and len(rows)<=20:
                selected_cells = cells
            label = locator if len(rows)<=20 else f'{locator}，原表第{start+1}—{stop}行'
            self.add('table',table_text(part),label,table={'rows':part,'cells':selected_cells,
                     'row_start':start+1,'row_end':stop,'total_rows':len(rows)}, **metadata)

    def image(self, image, locator, *, page=None, image_name=None):
        from PIL import ImageOps
        import numpy as np
        image = ImageOps.exif_transpose(image).convert('RGB')
        if image.width*image.height > MAX_PIXELS:
            raise ValueError('asset_image_pixel_limit')
        image.thumbnail((2400,3600))
        filename = image_name or f'image-{len(self.artifacts)+1:03d}.png'
        image.save(self.output/filename,format='PNG')
        if self.ocr_provider == 'bailian':
            while (self.output/filename).stat().st_size > 10*1024*1024:
                image.thumbnail((max(1,int(image.width*.75)), max(1,int(image.height*.75))))
                image.save(self.output/filename,format='PNG')
        self.artifacts.append(filename)
        if self.ocr_provider == 'bailian':
            self.add('image', '等待云端文字识别', locator, trusted=False, page=page,
                     preview=filename, image_size=[image.width,image.height], ocr_pending=True)
            return
        if self.engine is None:
            from rapidocr_onnxruntime import RapidOCR
            # This pinned distribution contains its ONNX models; never accept a remote URL.
            import rapidocr_onnxruntime
            models = Path(rapidocr_onnxruntime.__file__).parent/'models'
            paths = list(models.glob('*.onnx'))
            if len(paths)<3:
                raise ValueError('asset_ocr_models_missing')
            self.engine = RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1)
        result, _ = self.engine(np.array(image))
        lines = []
        for polygon,text,score in result or []:
            xs,ys = zip(*polygon)
            bbox = [round(min(xs)),round(min(ys)),round(max(xs)),round(max(ys))]
            lines.append({'text':clean(text),'confidence':round(float(score),4),'bbox':bbox})
        if not lines:
            self.warnings.append(f'{locator}：未识别到可靠文字；保留原图，不推断图像含义。')
            self.add('image','未识别到可靠文字；请核对原图。',locator,trusted=False,page=page,
                     preview=filename,image_size=[image.width,image.height])
            return
        lines.sort(key=lambda row:(round(row['bbox'][1]/15),row['bbox'][0]))
        low = sum(row['confidence']<.65 for row in lines)
        if low:
            self.warnings.append(f'{locator}：有{low}处低置信识别，未作为回答依据。')
        for row in lines:
            self.add('ocr',row['text'],locator, page=page, bbox=row['bbox'],
                     confidence=row['confidence'],trusted=row['confidence']>=.65,
                     preview=filename,image_size=[image.width,image.height])
        self.grid_table(np.array(image),lines,locator,page=page,preview=filename)

    def grid_table(self, array, lines, locator, **metadata):
        """Restore regular ruled grids; do not infer merged/wireless table structure."""
        import cv2
        gray = cv2.cvtColor(array,cv2.COLOR_RGB2GRAY)
        mask = cv2.threshold(gray,180,255,cv2.THRESH_BINARY_INV)[1]
        horizontal = cv2.morphologyEx(mask,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_RECT,(max(30,array.shape[1]//12),1)))
        vertical = cv2.morphologyEx(mask,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_RECT,(1,max(30,array.shape[0]//15))))
        def centers(values):
            groups=[]
            for index in values:
                if not groups or index-groups[-1][-1]>3: groups.append([int(index)])
                else: groups[-1].append(int(index))
            return [round(sum(group)/len(group)) for group in groups]
        import numpy as np
        xs=centers(np.flatnonzero((vertical>0).sum(axis=0)>array.shape[0]*.20))
        ys=centers(np.flatnonzero((horizontal>0).sum(axis=1)>array.shape[1]*.35))
        if not (2<=len(xs)<=25 and 2<=len(ys)<=100):
            return
        # A partial line may be a merged cell. Retain OCR positions but refuse a guessed grid.
        if any((horizontal[y,xs[0]:xs[-1]]>0).mean()<.7 for y in ys):
            self.warnings.append(f'{locator}：疑似合并或不规则表格，行列关系需核对。')
            return
        rows=[['' for _ in range(len(xs)-1)] for _ in range(len(ys)-1)]
        for line in lines:
            if line['confidence']<.65:continue
            x=(line['bbox'][0]+line['bbox'][2])/2;y=(line['bbox'][1]+line['bbox'][3])/2
            ci=next((i for i in range(len(xs)-1) if xs[i]<=x<xs[i+1]),None)
            ri=next((i for i in range(len(ys)-1) if ys[i]<=y<ys[i+1]),None)
            if ci is not None and ri is not None:rows[ri][ci]+=(' ' if rows[ri][ci] else '')+line['text']
        self.table(rows,locator+'，规则网格表格',bbox=[xs[0],ys[0],xs[-1],ys[-1]],**metadata)

    def pdf(self, path):
        from pypdf import PdfReader, overwrite_configuration
        import pdfplumber
        import pypdfium2 as pdfium
        overwrite_configuration(maximum_declared_stream_length=2*1024*1024,
                                zlib_maximum_output_length=2*1024*1024,page_tree_maximum_entries=1000)
        reader=PdfReader(path,strict=True)
        if reader.is_encrypted:raise ValueError('asset_pdf_encrypted')
        if not 1<=len(reader.pages)<=50:raise ValueError('asset_pdf_page_limit')
        pdf=pdfium.PdfDocument(str(path))
        with pdfplumber.open(path) as document:
            for index,page in enumerate(document.pages):
                stream=reader.pages[index].get_contents()
                if stream is not None and len(stream.get_data())>2*1024*1024:
                    raise ValueError('asset_pdf_stream_limit')
                text=page.extract_text() or ''
                images=page.images
                image_area=sum(max(0,row['x1']-row['x0'])*max(0,row['bottom']-row['top']) for row in images)
                if len(text.strip())<40 or '\ufffd' in text or image_area>page.width*page.height*.65:
                    rendered=pdf[index].render(scale=min(2,2400/page.width)).to_pil()
                    self.image(rendered,f'物理第{index+1}页',page=index+1,image_name=f'page-{index+1:03d}.png')
                    continue
                tables=page.find_tables()
                def outside(obj):
                    if obj.get('object_type')!='char':return True
                    x=(obj['x0']+obj['x1'])/2;y=(obj['top']+obj['bottom'])/2
                    return not any(t.bbox[0]<=x<=t.bbox[2] and t.bbox[1]<=y<=t.bbox[3] for t in tables)
                prose=page.filter(outside).extract_text() or ''
                self.add('text',prose,f'物理第{index+1}页',page=index+1)
                for number,table in enumerate(tables,1):
                    self.table(table.extract(),f'物理第{index+1}页，表格{number}',page=index+1,bbox=list(table.bbox),coordinate_system='pdf_points_top_left')
                if len(images)>8:
                    self.warnings.append(f'物理第{index+1}页：图片区域超过8处，超出部分未识别。')
                for number,image in enumerate(images[:8],1):
                    if image['x1']-image['x0']<30 or image['bottom']-image['top']<20:continue
                    render=pdf[index].render(scale=min(2,2400/page.width)).to_pil()
                    sx=render.width/page.width;sy=render.height/page.height
                    crop=render.crop((max(0,int(image['x0']*sx)),max(0,int(image['top']*sy)),
                                      min(render.width,int(image['x1']*sx)),min(render.height,int(image['bottom']*sy))))
                    self.image(crop,f'物理第{index+1}页，图片{number}',page=index+1)
        pdf.close()

    def docx(self,path):
        from docx import Document
        from docx.text.paragraph import Paragraph
        from docx.table import Table
        from docx.oxml.ns import qn
        from PIL import Image
        document=Document(path)
        image_ids=set()
        def paragraph_images(paragraph,locator):
            for blip in paragraph._p.xpath('.//a:blip'):
                rid=blip.get(qn('r:embed'))
                if not rid:
                    self.warnings.append(locator+'：外部图片未自动访问。');continue
                if rid in image_ids:continue
                image_ids.add(rid)
                raw=paragraph.part.related_parts[rid].blob
                with Image.open(BytesIO(raw)) as image:self.image(image.copy(),locator+'，嵌入图片')
        def table_block(table,locator,depth=0):
            if depth>5:raise ValueError('asset_nested_table_limit')
            rows=[];positions={}
            for ri,row in enumerate(table.rows):
                values=[]
                for ci,cell in enumerate(row.cells):
                    key=cell._tc
                    if key not in positions:positions[key]=[]
                    positions[key].append((ri,ci,cell))
                    values.append(cell.text)
                rows.append(values)
            cells=[]
            for points in positions.values():
                top=min(p[0] for p in points);left=min(p[1] for p in points)
                cells.append({'row':top,'col':left,'rowspan':max(p[0] for p in points)-top+1,
                              'colspan':max(p[1] for p in points)-left+1,'text':points[0][2].text})
                cell=points[0][2]
                for paragraph in cell.paragraphs:paragraph_images(paragraph,locator)
                for inner in cell.tables:table_block(inner,locator+'，嵌套表',depth+1)
            self.table(rows,locator,cells=cells)
        for index,block in enumerate(document.iter_inner_content(),1):
            locator=f'正文块{index}'
            if isinstance(block,Paragraph):
                self.add('text',block.text,locator);paragraph_images(block,locator)
            elif isinstance(block,Table):table_block(block,locator+'，表格')
        for index,node in enumerate(document.element.xpath('.//w:txbxContent'),1):
            self.add('text','\n'.join(node.xpath('.//w:t/text()')),f'文本框{index}')
        with zipfile.ZipFile(path) as archive:
            if any(name.startswith('word/embeddings/') for name in archive.namelist()):
                self.warnings.append('文档有嵌入对象，未自动执行或递归解析。')
            if 'word/footnotes.xml' in archive.namelist() or 'word/endnotes.xml' in archive.namelist():
                self.warnings.append('文档含脚注／尾注，需核对其是否影响当前问题。')

    def spreadsheet(self,path):
        if path.suffix.lower()=='.xlsx':
            from openpyxl import load_workbook
            values=load_workbook(path,data_only=True,keep_links=False)
            formulas=load_workbook(path,data_only=False,keep_links=False)
            for sheet in values:
                if sheet.max_row>5000 or sheet.max_column>100:raise ValueError('asset_sheet_limit')
                rows=[]
                for ri,row in enumerate(sheet.iter_rows(),1):
                    result=[]
                    for cell in row:
                        value=cell.value;formula=formulas[sheet.title].cell(ri,cell.column).value
                        if isinstance(formula,str) and formula.startswith('=') and value is None:
                            value='[公式结果未缓存]'
                            self.warnings.append(f'{sheet.title}!{cell.coordinate}：公式无缓存，不能确认数值。')
                        if isinstance(value,(datetime,date)):value=value.isoformat()
                        elif isinstance(value,(int,float)) and '%' in cell.number_format:value=f'{value*100:g}%'
                        result.append('' if value is None else str(value))
                    rows.append(result)
                while rows and not any(rows[-1]):rows.pop()
                cells=[]
                for merged in sheet.merged_cells.ranges:
                    cells.append({'row':merged.min_row-1,'col':merged.min_col-1,'rowspan':merged.max_row-merged.min_row+1,
                                  'colspan':merged.max_col-merged.min_col+1,'text':clean(sheet.cell(merged.min_row,merged.min_col).value)})
                self.table(rows,f'工作表“{sheet.title}” A1:{sheet.cell(max(1,len(rows)),max(1,sheet.max_column)).coordinate}',cells=cells,sheet=sheet.title)
                from PIL import Image
                from openpyxl.utils.cell import get_column_letter
                for index,image in enumerate(sheet._images,1):
                    marker=getattr(image.anchor,'_from',None)
                    cell=f'{get_column_letter(marker.col+1)}{marker.row+1}' if marker else f'图片{index}'
                    with Image.open(BytesIO(image._data())) as bitmap:
                        self.image(bitmap.copy(),f'工作表“{sheet.title}” {cell}，嵌入图片{index}')
                if sheet._charts:self.warnings.append(f'工作表“{sheet.title}”：图表语义未自动解释，需结合原件核对。')
            values.close();formulas.close()
        else:
            import xlrd
            book=xlrd.open_workbook(str(path),formatting_info=True,on_demand=True)
            for sheet in book.sheets():
                if sheet.nrows>5000 or sheet.ncols>100:raise ValueError('asset_sheet_limit')
                rows=[]
                for ri in range(sheet.nrows):
                    row=[]
                    for ci in range(sheet.ncols):
                        cell=sheet.cell(ri,ci);value=cell.value
                        if cell.ctype==xlrd.XL_CELL_DATE:value=xlrd.xldate.xldate_as_datetime(value,book.datemode).isoformat()
                        elif cell.ctype==xlrd.XL_CELL_NUMBER and float(value).is_integer():value=int(value)
                        row.append('' if cell.ctype in (xlrd.XL_CELL_EMPTY,xlrd.XL_CELL_BLANK) else str(value))
                    rows.append(row)
                cells=[{'row':r0,'col':c0,'rowspan':r1-r0,'colspan':c1-c0,'text':rows[r0][c0]} for r0,r1,c0,c1 in sheet.merged_cells]
                self.table(rows,f'工作表“{sheet.name}” R1C1:R{sheet.nrows}C{sheet.ncols}',cells=cells,sheet=sheet.name)
            book.release_resources()
            self.warnings.append('旧版Excel读取已保存单元格值；公式未重算，嵌入图表／图片未递归解析。')

    def legacy_doc(self,path):
        distribution=os.environ.get('BJUT_DOC_WSL_DISTRIBUTION')
        if not distribution:raise ValueError('asset_office_distribution_missing')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,63}',distribution):
            raise ValueError('asset_office_distribution_invalid')
        if not os.environ.get('BJUT_PARSER_ROOT') or not Path(os.environ['BJUT_PARSER_ROOT']).is_absolute():
            raise ValueError('asset_office_runtime_missing')
        config_path=Path(os.environ['BJUT_PARSER_ROOT'])/'office-runtime.json'
        if not config_path.is_file():raise ValueError('asset_office_runtime_missing')
        cfg=json.loads(config_path.read_text('utf-8'))
        executable=cfg.get('linux_executable','')
        def linux(value):
            raw=str(Path(value).resolve()).replace('\\','/')
            return '/mnt/'+raw[0].lower()+raw[2:]
        if not executable.startswith(linux(Path(os.environ['BJUT_PARSER_ROOT']))+'/') or cfg.get('network_isolation')!='unshare-root-net':
            raise ValueError('asset_office_runtime_invalid')
        converted=self.output/'office';converted.mkdir(exist_ok=True)
        profile=self.output/'office-profile';profile.mkdir(exist_ok=True)
        user=profile/'user';user.mkdir(exist_ok=True)
        (user/'registrymodifications.xcu').write_text('''<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry"><item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item></oor:items>''',encoding='utf-8')
        command=['wsl.exe','-d',distribution,'-u','root','-e','unshare','-n','--','env','LD_LIBRARY_PATH='+cfg.get('library_path',''),'SAL_USE_VCLPLUGIN=svp','timeout','-k','3','120',executable,
                 '-env:UserInstallation=file://'+linux(profile),'--headless','--nologo','--nodefault','--norestore',
                 '--convert-to','docx:Office Open XML Text','--outdir',linux(converted),linux(path)]
        result=subprocess.run(command,capture_output=True,timeout=130,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        (self.output/'office-conversion-status.json').write_text(json.dumps({'exit_code':result.returncode,
            'output_created':(converted/(path.stem+'.docx')).is_file(),
            'load_rejected':b'source file could not be loaded' in result.stderr.lower(),
            'output_bytes':len(result.stdout),'error_bytes':len(result.stderr)}),encoding='utf-8')
        output=converted/(path.stem+'.docx')
        if result.returncode or not output.is_file():raise ValueError('asset_doc_conversion_failed')
        inspect_zip(output)
        self.docx(output)
        self.artifacts.append('office/'+output.name)
        self.warnings.append('旧版Word经本地断网转换解析；定位为转换版本的段落／表格，不冒称原生页码。')

    def parse(self,path,name):
        path=Path(path).resolve();suffix=Path(name).suffix.lower();raw=path.read_bytes()
        if suffix not in EXTENSIONS:raise ValueError('asset_format_unsupported')
        if not 0<len(raw)<=MAX_BYTES:raise ValueError('asset_size_limit')
        if suffix in {'.docx','.xlsx'}:inspect_zip(path)
        if suffix in {'.doc','.xls'}:
            if not raw.startswith(OLE):raise ValueError('asset_ole_signature_invalid')
            import olefile
            with olefile.OleFileIO(path) as compound:
                streams=compound.listdir()
                if any(any('vba' in part.lower() or part.lower()=='macros' for part in parts) for parts in streams):
                    raise ValueError('asset_macro_document_rejected')
                if suffix=='.doc' and not compound.exists('WordDocument'):raise ValueError('asset_ole_signature_invalid')
        if suffix=='.pdf':
            if not raw.startswith(b'%PDF-'):raise ValueError('asset_pdf_signature_invalid')
            self.pdf(path)
        elif suffix=='.docx':self.docx(path)
        elif suffix=='.doc':self.legacy_doc(path)
        elif suffix in {'.xls','.xlsx'}:self.spreadsheet(path)
        elif suffix in {'.jpg','.jpeg','.png','.webp','.gif'}:
            from PIL import Image
            Image.MAX_IMAGE_PIXELS=MAX_PIXELS
            warnings.simplefilter('error',Image.DecompressionBombWarning)
            expected_fmt={'.png':'PNG','.jpg':'JPEG','.jpeg':'JPEG','.webp':'WEBP','.gif':'GIF'}[suffix]
            with Image.open(path) as image:
                if image.format not in MEDIA_IMAGE_FORMATS:raise ValueError('asset_image_signature_invalid')
                if image.format != expected_fmt:
                    self.warnings.append('图片扩展名与实际编码不同，按经解码验证的'+image.format+'内容读取；保留原件文件名。')
                if image.format=='GIF':
                    try:image.seek(0)
                    except EOFError:pass
                self.image(image.copy(),'原图')
        elif suffix in {'.txt','.md'}:self.add('text',raw.decode('utf-8-sig'),'全文')
        else:
            from bs4 import BeautifulSoup
            soup=BeautifulSoup(raw,'html.parser')
            for node in soup.find_all(['script','style','iframe','object','embed']):node.decompose()
            for index,table in enumerate(soup.find_all('table'),1):
                rows=[];cells=[];occupied={}
                for ri,tr in enumerate(tr for tr in table.find_all('tr') if tr.find_parent('table') is table):
                    ci=0
                    for cell in tr.find_all(['td','th'],recursive=False):
                        while (ri,ci) in occupied:ci+=1
                        rs=max(1,min(100,int(cell.get('rowspan',1))));cs=max(1,min(100,int(cell.get('colspan',1))))
                        text=' '.join(str(node).strip() for node in cell.find_all(string=True) if node.find_parent('table') is table).strip()
                        cells.append({'row':ri,'col':ci,'rowspan':rs,'colspan':cs,'text':text})
                        for y in range(ri,ri+rs):
                            for x in range(ci,ci+cs):occupied[y,x]=text if (y,x)==(ri,ci) else ''
                        ci+=cs
                height=max((y for y,x in occupied),default=-1)+1;width=max((x for y,x in occupied),default=-1)+1
                rows=[[occupied.get((y,x),'') for x in range(width)] for y in range(height)]
                self.table(rows,f'正文表格{index}',cells=cells)
        trusted=[block for block in self.blocks if block.get('trusted')]
        body='\n\n'.join('## '+block['id']+' · '+block['locator']+'\n'+block['text'] for block in trusted)
        return {'parser_version':VERSION,'original_sha256':sha256(raw).hexdigest(),'blocks':self.blocks,
                'body':body,'warnings':list(dict.fromkeys(self.warnings)),
                'artifacts':self.artifacts,'artifact_sha256':{name:sha256((self.output/name).read_bytes()).hexdigest() for name in self.artifacts},
                'status':'ready' if body and not self.warnings else 'partial' if body else 'needs_review'}


def inspect_zip(path):
    with zipfile.ZipFile(path) as archive:
        entries=archive.infolist()
        if len(entries)>2000 or sum(entry.file_size for entry in entries)>50*1024*1024:
            raise ValueError('asset_zip_expansion_limit')
        for entry in entries:
            if entry.flag_bits & 1 or '..' in Path(entry.filename).parts or entry.filename.startswith(('/','\\')):
                raise ValueError('asset_zip_invalid')
            if entry.file_size>max(1024*1024,entry.compress_size*200):raise ValueError('asset_zip_expansion_limit')
        names=archive.namelist()
        required='word/document.xml' if Path(path).suffix.lower()=='.docx' else 'xl/workbook.xml'
        if required not in names:raise ValueError('asset_ooxml_signature_invalid')
        if any('vbaproject' in name.lower() for name in names):raise ValueError('asset_macro_document_rejected')


def deny_network():
    def deny(*args,**kwargs):raise RuntimeError('asset_worker_network_denied')
    socket.socket.connect=deny
    socket.socket.connect_ex=deny
    socket.getaddrinfo=deny


def _rgb_on_white(image):
    from PIL import Image
    if image.mode in {'RGBA', 'LA'} or (image.mode == 'P' and 'transparency' in image.info):
        rgba = image.convert('RGBA')
        canvas = Image.new('RGB', rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[3])
        return canvas
    return image.convert('RGB')


def process_media_thumbnail(path, output_dir, *, max_size=(1280, 1600)):
    """Decode untrusted image bytes, apply zero-cost junk filters, and write a re-encoded thumbnail."""
    from PIL import Image, ImageOps, features
    path = Path(path).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    raw = path.read_bytes()
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError('asset_size_limit')
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    warnings.simplefilter('error', Image.DecompressionBombWarning)
    try:
        with Image.open(path) as opened:
            fmt = opened.format
            if fmt not in MEDIA_IMAGE_FORMATS:
                raise ValueError('asset_image_signature_invalid')
            if fmt == 'GIF':
                try:
                    opened.seek(0)
                except EOFError:
                    pass
            image = ImageOps.exif_transpose(opened.copy())
    except ValueError:
        raise
    except Exception:
        raise ValueError('asset_image_signature_invalid') from None
    width, height = int(image.width), int(image.height)
    if width < 100 or height < 100:
        return {'filtered': True, 'reason': 'small_image', 'width': width, 'height': height, 'format': fmt}
    if (width / height > 6.0 and height < 180) or (height / width > 12.0 and width < 150):
        return {'filtered': True, 'reason': 'decorative_strip', 'width': width, 'height': height, 'format': fmt}
    thumb = _rgb_on_white(image)
    thumb.thumbnail(max_size, Image.Resampling.LANCZOS)
    use_webp = bool(features.check('webp'))
    thumb_name = 'thumb.webp' if use_webp else 'thumb.png'
    thumb_mime = 'image/webp' if use_webp else 'image/png'
    thumb_path = output_dir / thumb_name
    if use_webp:
        thumb.save(thumb_path, format='WEBP', quality=82, method=4)
    else:
        thumb.save(thumb_path, format='PNG', optimize=True)
    thumb_sha = sha256(thumb_path.read_bytes()).hexdigest()
    return {
        'filtered': False,
        'format': fmt,
        'width': width,
        'height': height,
        'thumb_name': thumb_name,
        'thumb_mime': thumb_mime,
        'thumb_sha256': thumb_sha,
    }


def main():
    request=json.loads(sys.stdin.buffer.read(16384))
    deny_network()
    try:
        if request.get('operation')=='media_thumbnail':
            result=process_media_thumbnail(Path(request['path']),Path(request['output']))
        else:
            provider = request.get('ocr_provider', 'bailian')
            if request.get('local_inference_allowed') is False and provider != 'bailian':
                raise ValueError('asset_local_ocr_disabled')
            result=Parser(Path(request['output']),ocr_provider=provider).parse(Path(request['path']),request['name'])
    except Exception as error:
        code=str(error) if isinstance(error,ValueError) and re.fullmatch(r'asset_[a-z_]+',str(error)) else 'asset_parse_failed'
        result={'error':code,'error_type':type(error).__name__}
    sys.stdout.buffer.write(json.dumps(result,ensure_ascii=False).encode('utf-8'))


if __name__=='__main__':main()
