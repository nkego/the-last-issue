import json
from pathlib import Path
root = Path(__file__).resolve().parent
data = json.loads((root / 'catalog.json').read_text(encoding='utf-8'))
assert data and all(isinstance(item['year'], int) for item in data)
years = [item['year'] for item in data]
assert years == sorted(set(years)), 'Years must be unique and increasing'
path = root / 'index.html'
html = path.read_text(encoding='utf-8')
marker = '<script id="catalog" type="application/json">'
i = html.index(marker) + len(marker)
j = html.index('</script>', i)
payload = json.dumps(data, ensure_ascii=False, indent=2).replace('</', '<\\/')
path.write_text(html[:i] + payload + html[j:], encoding='utf-8')
print(f'Synchronized {len(data)} issues')
