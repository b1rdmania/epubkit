"""End-to-end pipeline test: build a real EPUB, run it through process_epub.

Covers the image path (Pillow), the XHTML path (lxml) and the upload path
(python-multipart), so a dependency bump that breaks any of them fails here
rather than in production.
"""
import os
import tempfile
import zipfile
from io import BytesIO
from urllib.parse import quote, unquote

import pytest

from lxml import etree
from PIL import Image, ImageDraw

from epub_processor import process_epub, ProcessingOptions
from epub_structure import update_css_references, update_xhtml_references

CONTAINER = ('<?xml version="1.0"?><container version="1.0" '
             'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
             '<rootfiles><rootfile full-path="OEBPS/content.opf" '
             'media-type="application/oebps-package+xml"/></rootfiles></container>')

OPF = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">urn:uuid:test</dc:identifier>
    <dc:title>Der Verkäufer</dc:title>
    <dc:creator>Käthe Müller</dc:creator>
    <dc:language>de</dc:language>
    <dc:date>1965-01-01</dc:date>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/>
    <item id="img1" href="plate.jpg" media-type="image/jpeg"/>
    <item id="css" href="style.css" media-type="text/css"/>
  </manifest>
  <spine><itemref idref="c1"/></spine>
</package>'''

NAV = ('<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
       'xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc">'
       '<ol><li><a href="ch1.xhtml">Kapitel 1</a></li></ol></nav></body></html>')

# Deliberately malformed (unclosed <br>) so the recovery parser runs.
CH1 = ('<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Kapitel</title>'
       '<link rel="stylesheet" href="style.css"/></head><body>'
       '<h1 class="kapitelüberschrift">Kapitel 1</h1>'
       '<p>Während ihre Schwester die Lehre als Verkäuferin abgebrochen hatte, '
       'trug sie Kopfhörer.<br></p>'
       '<p>»Wie geht’s Mutter übrigens?«</p>'
       '<img src="plate.jpg" alt="Tafel"/>'
       '</body></html>')

CSS = '.kapitelüberschrift { color: #333; } .unused-rule { color: red; }'


def build_epub(path):
    tmp = tempfile.mkdtemp()
    cover = Image.new('RGB', (900, 1400), (200, 60, 60))
    ImageDraw.Draw(cover).rectangle([50, 50, 850, 400], fill=(20, 20, 120))
    cover_path = os.path.join(tmp, 'cover.png')
    cover.save(cover_path)

    plate = Image.new('RGB', (1600, 1200), (30, 160, 90))
    ImageDraw.Draw(plate).ellipse([100, 100, 1500, 1100], fill=(240, 240, 30))
    plate_path = os.path.join(tmp, 'plate.jpg')
    plate.save(plate_path, quality=95)

    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', CONTAINER)
        z.writestr('OEBPS/content.opf', OPF)
        z.writestr('OEBPS/nav.xhtml', NAV)
        z.writestr('OEBPS/ch1.xhtml', CH1)
        z.writestr('OEBPS/style.css', CSS)
        z.write(cover_path, 'OEBPS/cover.png')
        z.write(plate_path, 'OEBPS/plate.jpg')

def _process():
    work = tempfile.mkdtemp()
    src = os.path.join(work, 'in.epub')
    dst = os.path.join(work, 'out.epub')
    build_epub(src)
    report = process_epub(src, dst, ProcessingOptions())
    return src, dst, report


def test_pipeline_produces_a_smaller_epub():
    src, dst, report = _process()
    assert report.success, report.error
    assert os.path.exists(dst)
    assert os.path.getsize(dst) < os.path.getsize(src)


def test_pipeline_keeps_images():
    _, dst, _ = _process()
    with zipfile.ZipFile(dst) as z:
        images = [n for n in z.namelist()
                  if n.lower().endswith(('.jpg', '.jpeg', '.png'))]
    assert images


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('occupied', [False, True])
def test_colliding_image_names(tmp_path, reverse, occupied):
    # Different dimensions identify each illustration after JPEG conversion.
    images = {
        'cover': ('Book Art/image.png', (40, 75)),
        'plate': ('Book Art/image.jpeg', (90, 55)),
        'icon': ('Icons/image.png', (16, 16)),
    }
    if occupied:
        images['original'] = ('Book Art/image.jpg', (50, 40))
        images['skipped'] = ('Book Art/image_2.jpg', None)  # Cannot be decoded.

    src, dst = tmp_path / 'in.epub', tmp_path / 'out.epub'
    opf = etree.fromstring(OPF.encode())
    manifest = opf.find('{*}manifest')
    for item in list(manifest):
        if item.get('media-type').startswith('image/'):
            manifest.remove(item)
    manifest.find('{*}item[@id="c1"]').set('href', 'Text/ch1.xhtml')
    manifest.find('{*}item[@id="css"]').set('href', 'Styles/style.css')
    with zipfile.ZipFile(src, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', CONTAINER)
        z.writestr('OEBPS/nav.xhtml', NAV.replace('ch1.xhtml', 'Text/ch1.xhtml'))
        z.writestr('OEBPS/Text/ch1.xhtml',
                   '<html xmlns="http://www.w3.org/1999/xhtml"><head>'
                   '<link rel="stylesheet" href="../Styles/style.css"/></head>'
                   '<body style="background-image:url(../Book%20Art/image.png)">'
                   '<img src="../Book%20Art/image.jpeg#panel"/><img src="../Icons/image.png"/>'
                   '</body></html>')
        z.writestr('OEBPS/Styles/style.css',
                   'body { background-image: url("../Book%20Art/image.png"); }')
        order = reversed(images) if reverse else images
        for ident in order:
            href, size = images[ident]
            fmt = 'PNG' if href.endswith('.png') else 'JPEG'
            item = etree.SubElement(manifest, 'item', id=ident, href=quote(href))
            item.set('media-type', 'image/' + fmt.lower())
            if ident == 'cover':
                item.set('properties', 'cover-image')
            if size:
                buffer = BytesIO()
                color = 'red' if ident == 'cover' else 'blue'
                Image.new('RGB', size, color).save(buffer, fmt)
                data = buffer.getvalue()
            else:
                data = b'undecodable'
            z.writestr('OEBPS/' + href, data)
        z.writestr('OEBPS/content.opf', etree.tostring(opf))

    report = process_epub(str(src), str(dst))
    assert report.success, report.error
    with zipfile.ZipFile(dst) as z:
        opf = etree.fromstring(z.read('OEBPS/content.opf'))
        items = {i.get('id'): i for i in opf.find('{*}manifest')}
        refs = {key: items[key].get('href') for key in images}
        assert len(set(refs.values())) == len(images)
        assert refs['icon'] == 'Icons/image.jpg'
        assert refs['cover'].startswith('Book%20Art/')
        assert items['cover'].get('properties') == 'cover-image'
        for key, (original, size) in images.items():
            data = z.read('OEBPS/' + unquote(refs[key]))
            assert items[key].get('media-type') == 'image/jpeg'
            if original.endswith('.jpg'):
                assert refs[key] == quote(original)
            if size:
                with Image.open(BytesIO(data)) as image:
                    assert image.format == 'JPEG'
                    assert image.size == size
            else:
                assert data == b'undecodable'
        chapter = etree.fromstring(z.read('OEBPS/Text/ch1.xhtml'))
        sources = chapter.xpath('//*[local-name()="img"]/@src')
        assert sources == ['../' + refs['plate'] + '#panel', '../' + refs['icon']]
        assert '../' + refs['cover'] in chapter.find('{*}body').get('style')
        assert '../' + refs['cover'] in z.read('OEBPS/Styles/style.css').decode()


def test_generated_cover_is_not_redirected_to_a_split_page(tmp_path):
    src, dst = tmp_path / 'in.epub', tmp_path / 'out.epub'
    # The portrait occupies the default cover name. Splitting the spread
    # frees the next candidate, but its old references still need rewriting.
    portrait = 'images/cover_generated.jpg'
    spread = 'images/cover_generated_2.jpg'
    opf = etree.fromstring(OPF.encode())
    item = opf.find('.//{*}item[@id="cover"]')
    item.attrib.clear()
    item.attrib.update({'id': 'portrait', 'href': portrait, 'media-type': 'image/jpeg'})
    opf.find('.//{*}item[@id="img1"]').set('href', spread)
    with zipfile.ZipFile(src, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip')
        z.writestr('META-INF/container.xml', CONTAINER)
        z.writestr('OEBPS/content.opf', etree.tostring(opf))
        z.writestr('OEBPS/nav.xhtml', NAV)
        z.writestr('OEBPS/ch1.xhtml', CH1.replace('plate.jpg', spread))
        z.writestr('OEBPS/style.css', CSS)
        for name, size in [(portrait, (24, 36)), (spread, (160, 60))]:
            data = BytesIO()
            Image.new('RGB', size, 'black').save(data, 'JPEG')
            z.writestr('OEBPS/' + name, data.getvalue())

    report = process_epub(str(src), str(dst), ProcessingOptions(light_novel_mode=True))
    assert report.success, report.error
    assert report.cover_generated
    with zipfile.ZipFile(dst) as z:
        opf = etree.fromstring(z.read('OEBPS/content.opf'))
        refs = {item.get('id'): item.get('href') for item in opf.find('{*}manifest')}
        chapter = etree.fromstring(z.read('OEBPS/ch1.xhtml'))
        assert chapter.find('.//{*}img').get('src') == refs['img1']
        for key, size in [('cover-image-generated', (480, 800)), ('img1', (80, 60)),
                          ('portrait', (24, 36))]:
            with Image.open(BytesIO(z.read('OEBPS/' + refs[key]))) as image:
                assert image.size == size


def test_colon_in_local_image_name_stays_relative(tmp_path):
    chapter, css = tmp_path / 'ch.xhtml', tmp_path / 'style.css'
    external = 'https://example.org/x:y.png'
    chapter.write_text(f'<html><img src="./x:y.png?size=2#panel"/><img src="{external}"/></html>')
    css.write_text(f'body {{ background: url(./x:y.png), url({external}); }}')
    renames = {'Images/x:y.png': 'Images/x:y.jpg'}
    update_xhtml_references(str(chapter), renames, 'Images')
    update_css_references(str(css), renames, 'Images')
    assert etree.parse(str(chapter)).xpath('//img/@src') == ['./x:y.jpg?size=2#panel', external]
    assert css.read_text() == f'body {{ background: url(./x:y.jpg), url({external}); }}'


def test_pipeline_keeps_text_intact():
    _, dst, _ = _process()
    with zipfile.ZipFile(dst) as z:
        chapter = next(z.read(n).decode('utf-8', 'replace')
                       for n in z.namelist() if n.endswith('ch1.xhtml'))
    assert 'Verkäuferin' in chapter
    assert 'Ã' not in chapter


def test_web_api_inspects_and_processes():
    import web_api

    work = tempfile.mkdtemp()
    src = os.path.join(work, 'in.epub')
    build_epub(src)

    info = web_api.inspect_upload(src, 'Der Verkäufer.epub', os.path.getsize(src))
    assert info['error'] is None
    assert info['metadata']['title'] == 'Der Verkäufer'

    seen = []
    dst = os.path.join(work, 'out.epub')
    report = web_api.run_process(src, dst, 'Der Verkäufer.epub', {'device': 'x4'},
                                 lambda pct, msg: seen.append(pct))
    assert report['success'], report['error']
    assert os.path.exists(dst)
    assert seen and max(seen) == 100


def test_web_api_rejects_bad_options():
    import web_api
    assert web_api.validate_options({'device': 'kindle'})
    assert web_api.validate_options({'filename_format': 'custom', 'filename_template': ' '})
    assert web_api.validate_options({}) == ''
