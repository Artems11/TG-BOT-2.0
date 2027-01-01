import re
from functools import lru_cache

import pymupdf


GAME_LABEL = re.compile(r'#\s*(?:19\s*[-–—]\s*21|19|20|21)\s*[_.\-–—]\s*(\d{1,2})\b')


def game_pages(texts, indices, keys):
    """Every question in a game variant uses the same condition and question slides."""
    variants = dict.fromkeys(int(key.split('_')[1]) for key in keys)
    labelled = {}
    for page in indices:
        for variant in {int(match) for match in GAME_LABEL.findall(texts[page - 1])}:
            labelled.setdefault(variant, []).append(page)
    if not labelled and variants and len(indices) in (len(variants), 2 * len(variants), 3 * len(variants)):
        per_variant = len(indices) // len(variants)
        labelled = {variant: indices[i:i + per_variant]
                    for i, variant in zip(range(0, len(indices), per_variant), sorted(variants))}
    return {key: labelled[variant] for key in keys
            if (variant := int(key.split('_')[1])) in labelled}


@lru_cache(maxsize=32)
def page_layout(path, topic, keys, python=False):
    """Locate labelled homework slides while keeping unlabelled PDFs browsable."""
    with pymupdf.open(path) as document:
        if document.is_encrypted or not 1 <= len(document) <= 180:
            raise ValueError('Нужен PDF без пароля и не длиннее 180 страниц')
        texts = [page.get_text() for page in document]
    if topic.startswith('Пробник · '):
        pages = list(range(1, len(texts) + 1))
        labelled = {}
        current = None
        for page, text in enumerate(texts, 1):
            match = re.match(r'\s*#\s*(\d{1,2})\b', text)
            if match:
                key = match[1]
                if key not in keys or (key in labelled and key != current):
                    break
                current = key
            if current is not None:
                labelled.setdefault(current, []).append(page)
        else:
            if tuple(labelled) == tuple(keys):
                return {'pages': pages, 'tasks': labelled}
        if len(pages) in (len(keys), len(keys) + 1):
            # A complete mock has 27 question slides and may have a title slide.
            return {'pages': pages, 'tasks': {key: [page] for key, page in zip(keys, pages[-len(keys):])}}
        return {'pages': pages, 'tasks': {}}
    marker = next((i + 1 for i, text in enumerate(texts)
                   if re.search(r'домашняя\s+работа', text[:180], re.I)), 0)
    indices = list(range(marker + 1, len(texts) + 1))
    if not indices:
        indices = list(range(1, len(texts) + 1))
    if topic == '№ 19–21':
        return {'pages': indices, 'tasks': game_pages(texts, indices, keys)}
    pages_by_task = {}
    if python:
        chapter = re.search(r'\d+(?:\.\d+)?', topic)
        prefix = chapter[0] if chapter else '1'
        for page in indices:
            match = re.search(r'#\s*(\d+(?:\.\d+)?)[_.](\d+)\b', texts[page - 1][:160])
            if match:
                pages_by_task.setdefault(f'{match[1]}_{match[2]}', []).append(page)
        if not pages_by_task:
            pages_by_task = {f'{prefix}_{i}': [page] for i, page in enumerate(indices, 1)}
    else:
        number = re.match(r'№ (\d+)', topic)
        for page in indices:
            for exam, index in re.findall(r'#\s*(\d+)_(\d+)', texts[page - 1]):
                task = index if number and exam == number[1] else None
                if task in keys:
                    pages_by_task.setdefault(task, []).append(page)
        if not pages_by_task and len(indices) == len(keys):
            pages_by_task = {key: [page] for key, page in zip(keys, indices)}
    return {'pages': indices, 'tasks': {key: sorted(set(pages)) for key, pages in pages_by_task.items()}}


def render_page(path, page):
    with pymupdf.open(path) as document:
        if document.is_encrypted or not 1 <= page <= len(document) or len(document) > 180:
            raise ValueError('Страница не найдена')
        source = document[page - 1]
        scale = 1360 / max(source.rect.width, source.rect.height)
        return source.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes('png')
