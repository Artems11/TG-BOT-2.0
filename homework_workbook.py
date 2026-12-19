"""Build separate homework workbooks from the named sheets in an XLSX."""
from copy import deepcopy
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from lxml import etree


SHEET_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL_ID = f'{{{OFFICE_REL}}}id'
WORKBOOK = 'xl/workbook.xml'
RELATIONS = 'xl/_rels/workbook.xml.rels'
TYPES = '[Content_Types].xml'
ROOT_RELS = '_rels/.rels'
SHARED = 'xl/sharedStrings.xml'


def split_homework_workbook(content, number, keys):
    expected = {f'{number}_{key}': key for key in keys}
    try:
        with ZipFile(BytesIO(content)) as book:
            files = book.infolist()
            if len(files) > 1024 or sum(file.file_size for file in files) > 160 * 1024**2:
                raise ValueError('Книга слишком большая после распаковки')
            return _split_sheets(book, expected)
    except (BadZipFile, etree.XMLSyntaxError, KeyError, TypeError, IndexError, OSError, RuntimeError) as error:
        raise ValueError('Не удалось прочитать книгу XLSX') from error


def _split_sheets(book, expected):
    def read_xml(path):
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        return etree.fromstring(book.read(path), parser=parser)

    workbook = read_xml(WORKBOOK)
    sheets = workbook.find(f'{{{SHEET_NS}}}sheets')
    relations = read_xml(RELATIONS)
    paths = {}
    for relation in relations:
        target = relation.get('Target', '')
        path = target[1:] if target.startswith('/') else 'xl/' + target
        if relation.get('TargetMode') != 'External' and '..' not in PurePosixPath(path).parts:
            paths[relation.get('Id')] = path
    chosen = {sheet.get('name'): sheet for sheet in sheets
              if sheet.get('name') in expected}
    missing = expected.keys() - chosen.keys()
    if missing:
        names = ', '.join(name for name in expected if name in missing)
        raise ValueError(f'В книге нет листов для домашки: {names}')

    root = read_xml(ROOT_RELS)
    for relation in list(root):
        if relation.get('Target', '').lstrip('/') != WORKBOOK:
            root.remove(relation)
    types = read_xml(TYPES)
    common = {path for path in ('xl/styles.xml', 'xl/theme/theme1.xml') if path in book.namelist()}
    old_strings = read_xml(SHARED) if SHARED in book.namelist() else None
    outputs = {}
    for label, key in expected.items():
        sheet = chosen[label]
        relation_id = sheet.get(REL_ID)
        sheet_path = paths[relation_id]
        if not sheet_path.startswith('xl/worksheets/'):
            raise ValueError(f'Лист {label} должен быть обычным листом Excel')
        worksheet = read_xml(sheet_path)
        if worksheet.find(f'.//{{{SHEET_NS}}}f') is not None:
            raise ValueError(f'На листе {label} есть формулы. Перед загрузкой замените их значениями')
        for node in list(worksheet):
            if etree.QName(node).localname in {'drawing', 'legacyDrawing', 'legacyDrawingHF', 'tableParts', 'oleObjects', 'controls', 'hyperlinks', 'extLst'}:
                worksheet.remove(node)
            for element in node.iter():
                element.attrib.pop(REL_ID, None)

        keep = common | {sheet_path}
        strings = _sheet_strings(worksheet, old_strings)
        if strings is not None:
            keep.add(SHARED)
        new_book = etree.Element(workbook.tag, nsmap={None: SHEET_NS, 'r': OFFICE_REL})
        for properties in workbook.findall(f'{{{SHEET_NS}}}workbookPr'):
            new_book.append(deepcopy(properties))
        new_sheets = etree.SubElement(new_book, sheets.tag)
        etree.SubElement(new_sheets, sheet.tag, name=label, sheetId='1', attrib={REL_ID: relation_id})
        new_relations = deepcopy(relations)
        for relation in list(new_relations):
            if paths.get(relation.get('Id')) not in keep:
                new_relations.remove(relation)
        new_types = deepcopy(types)
        for record in list(new_types):
            name = record.get('PartName')
            if name and name.lstrip('/') not in keep | {WORKBOOK}:
                new_types.remove(record)
        output = BytesIO()
        with ZipFile(output, 'w', compression=ZIP_DEFLATED) as archive:
            parts = {ROOT_RELS: root, TYPES: new_types, WORKBOOK: new_book,
                     RELATIONS: new_relations, sheet_path: worksheet}
            if strings is not None:
                parts[SHARED] = strings
            for path, xml in parts.items():
                archive.writestr(path, etree.tostring(xml, encoding='UTF-8', xml_declaration=True))
            for path in sorted(common):
                archive.writestr(path, book.read(path))
        outputs[key] = (label + '.xlsx', output.getvalue())
    return outputs


def _sheet_strings(worksheet, original):
    references = worksheet.xpath('.//s:c[@t="s"]/s:v', namespaces={'s': SHEET_NS})
    if not references:
        return None
    if original is None:
        raise ValueError('В книге отсутствует таблица строк')
    strings = etree.Element(original.tag, nsmap=original.nsmap)
    indices = {}
    for reference in references:
        old = int(reference.text)
        if old < 0:
            raise ValueError('Неверная ссылка на строку в книге')
        if old not in indices:
            indices[old] = len(indices)
            strings.append(deepcopy(original[old]))
        reference.text = str(indices[old])
    strings.set('count', str(len(references)))
    strings.set('uniqueCount', str(len(indices)))
    return strings
