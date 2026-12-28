import boto3
import colorsys
import hashlib
import json
import os
import re
import time
from html import escape
from string import Template
from urllib.parse import quote

from botocore.exceptions import ClientError

BUCKET_NAME = 'daniel-townsend-ellisrecipes'
SITE_URL = 'https://recipes.elliscode.com'
AUTHOR = 'Daniel Ellis Townsend'
PROCESSING_FILE_NAME = '.processing'
# The paths of the recipe pages written by the last run, so that pages no longer wanted can be deleted.
PAGES_FILE_NAME = '.pages'
SEARCH_INDEX_FILE_NAME = 'search-index.json'
SITEMAP_FILE_NAME = 'sitemap.xml'
# Folders of the site itself, which a recipe page must not be written into.
RESERVED_PATHS = ('css', 'js', 'img', 'markdown', 'blog', 'mcp-inbox')
COMMENT_RE = re.compile(r'<!--(.*?)-->', re.DOTALL)
PATH_RE = re.compile(r'[a-zA-Z0-9_-]+')
COLOR_RE = re.compile(r'#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})')
s3 = boto3.client('s3')
temp_path = '/tmp/index.html'


def lambda_handler(event, context):
    if does_s3_file_exist(bucket=BUCKET_NAME, key=PROCESSING_FILE_NAME):
        message = 'Looks like we\'re already processing, skipping...'
        print(message)
        return {
            'statusCode': 200,
            'body': message,
        }
    
    write_processing_file(bucket=BUCKET_NAME)
    
    # If this file were left behind after an error, every later run would be skipped
    try:
        print("Sleeping for 20 seconds to wait for all files to exist")
        time.sleep(20)

        built_from = generate_index()
    finally:
        delete_processing_file(bucket=BUCKET_NAME)

    # Anything saved while we were building was skipped by the check at the top. Now that the
    # processing file is gone, later saves start their own run, so one more pass is enough.
    if list_recipe_versions() != built_from:
        print('Recipes changed while generating, so generating once more...')
        generate_index()

    return {
        'statusCode': 200,
        'body': 'Successfully completed the generation ellisrecipes index file',
    }


def generate_index():
    """Writes index.html, the search index and the recipe pages. Returns the versions they were built from."""
    built_from = list_recipe_versions()

    standard_categories = [
        'Meals',
        'Sides',
        'Bread',
        'Soups',
        'Snacks',
        'Dips And Sauces',
        'Drinks',
        'Desserts',
        'Ingredients',
        'Baby Food',
        'Household',
    ]
    
    print(f'Generating keys for grouped_text dict...')
    grouped_text = {}
    for category in standard_categories:
        grouped_text[category] = []
    print(f'Finished generating keys for grouped_text dict!')
    
    print(f'Fetching all files from the {BUCKET_NAME}/markdown/ directory...')
    recipes = []
    for key, etag in built_from.items():
        if key.startswith('markdown/') and key.endswith('.md'):
            text = s3.get_object(Bucket=BUCKET_NAME, Key=key)['Body'].read().decode('utf-8')
            recipes.append(parse_recipe(key, etag, text))
    print(f'Finished fetching all files from the {BUCKET_NAME}/markdown/ directory!')
    
    generate_pages(recipes)
    generate_sitemap(recipes)
    search_index_url = generate_search_index(recipes)

    for recipe in recipes:
        grouped_text.setdefault(recipe['category'], []).append(render_card(recipe))

    print(f'Writing file to {temp_path}...')
    with open(temp_path, 'w') as f:
        f.write('''
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <title>Ellis Recipes</title>
    <meta name="description" content="Adaptations of recipes found on the internet">
    <meta name="author" content="elliscode.com">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" type="image/png" href="img/favicon.png">
    <link rel="stylesheet" href="css/stylesheet.css?v=004">
    <link rel="stylesheet" href="css/loader.css?v=002">
    <link rel="stylesheet" href="css/responsive.css?v=002">
    <noscript>
        <link rel="stylesheet" href="css/noscript.css?v=002" />
    </noscript>
</head>
<body id="body">
    <div id="wrapper">
        <h1>Ellis Recipes</h1>
        <div id="option-buttons" style="display: block;">
            <img id="set-screen-lock" class="screen-lock-off" src="img/transparent.png" alt="Set screen lock">
        </div>
        <div id="search-group" style="display: block;">
            <input input-group-name="recipes" type="text" id="search" placeholder="Search..." data-index="''')
        f.write(search_index_url)
        f.write('''">
            <button id="search-clear">&times;</button>
        </div>
        <div id="recipes" style="display: block;">
            <!-- recipe divs -->''')
        for category, recipe_list in grouped_text.items():
            f.write(f'<h2>{category}</h2>\n')
            for recipe in recipe_list:
                f.write(recipe)
        f.write('''
            <!-- end recipe divs -->
        </div>
    </div>
    <div id="info">
        <p>text copied</p>
    </div>
    <script src="js/recipe-tools.js?v=001"></script>
    <script src="js/ellisrecipes.js?v=008"></script>
    <script src="js/arrow-navigation.js?v=004"></script>
</body>
</html>''')
    print(f'Finished writing file to {temp_path}!')
    
    print(f'Copying {temp_path} file to {BUCKET_NAME}/index.html...')
    with open(temp_path, 'r') as f:
        s3.put_object(
            Bucket=BUCKET_NAME, 
            Key='index.html', 
            Body=f.read().encode('utf-8'), 
            # SourceFile='/tmp/index.html',
            ContentType='text/html',
        )
    print(f'Finished copying {temp_path} file to {BUCKET_NAME}/index.html!')

    return built_from


def list_recipe_versions():
    versions = {}
    for prefix in ('markdown/', 'blog/'):
        files = s3.list_objects_v2(Bucket=BUCKET_NAME, Prefix=prefix)
        versions.update({file['Key']: file['ETag'] for file in files.get('Contents', [])})
    return versions


def parse_recipe(key, etag, text):
    """Splits a recipe's markdown into its title, metadata, page settings and body lines. Nothing is escaped yet."""
    recipe = {
        'key': key,
        'version': etag.strip('"')[:8],
        'title': key,
        'servings': '1',
        'category': 'Uncategorized',
        'link': '',
        'tags': [],
        'page': parse_page_settings(key, text),
        'lines': [],
    }
    for line in COMMENT_RE.sub('', text).splitlines():
        line = line.strip()
        if line.startswith('# '):
            recipe['title'] = line.strip('# ')
        elif line.startswith('Servings:'):
            recipe['servings'] = line[9:].strip()
        elif line.startswith('Category:'):
            recipe['category'] = line[9:].strip()
        elif line.startswith('Link:'):
            recipe['link'] = line[5:].strip()
        elif line.startswith('Tags:'):
            recipe['tags'] = [tag.strip() for tag in line[5:].split(',') if tag.strip()]
        elif line:
            recipe['lines'].append(line)
    # recipe_url in mcp/lambda/recipes_mcp/recipes.py builds the same id
    recipe['id'] = re.sub(r'[^a-zA-Z0-9]+', '_', escape(recipe['category']).upper() + '_' + escape(recipe['title']).upper())
    return recipe


def parse_page_settings(key, text):
    """The JSON in a recipe's HTML comment, or None if it has no valid path and so gets no page of its own."""
    for comment in COMMENT_RE.findall(text):
        comment = comment.strip().strip('-').strip()
        if not comment.startswith('{'):
            continue
        try:
            settings = json.loads(comment)
        except ValueError as e:
            print(f'{key}: ignoring the comment, because it is not valid JSON: {e}')
            continue
        if 'path' not in settings:
            continue
        path = settings['path']
        if not isinstance(path, str) or not PATH_RE.fullmatch(path) or path.lower() in RESERVED_PATHS:
            print(f'{key}: ignoring the path {path!r}, because it is not allowed')
            continue
        page = {'path': path}
        for name in ('subtitle', 'time', 'calories'):
            value = settings.get(name)
            page[name] = str(value).strip() if isinstance(value, (str, int, float)) else ''
        for name, folder in (('image', 'img/'), ('blog', 'blog/')):
            value = settings.get(name) or ''
            if value and not (isinstance(value, str) and value.startswith(folder) and '..' not in value):
                print(f'{key}: ignoring the {name} {value!r}, because it is not in {folder}')
                value = ''
            page[name] = value
        color = settings.get('color') or ''
        if color and not (isinstance(color, str) and COLOR_RE.fullmatch(color)):
            print(f'{key}: ignoring the color {color!r}, because it is not like #c2185b')
            color = ''
        page['color'] = color
        return page
    return None


def render_card(recipe):
    """A card with only the title. js/ellisrecipes.js fetches the rest from data-md when it is opened."""
    url = f'{quote(recipe["key"])}?v={recipe["version"]}'
    page = f' data-page="/{recipe["page"]["path"]}/"' if recipe['page'] else ''
    output =  f'<div class="card" id="{recipe["id"]}" data-md="{url}"{page}>'
    output += f'<div class="flex"><h3 input-group-name="recipes" class="title">{escape(recipe["title"])}</h3></div>'
    output += f'<div class="content" style="display:none; position: relative; padding-bottom: 50px;"></div>'
    output += f'<div class="pindragimg green"></div>'
    output += f'\n</div>'
    return output


def generate_search_index(recipes):
    """Writes every recipe's words, for the search box, since the cards only have titles. Returns its address."""
    index = {}
    for recipe in recipes:
        text = ' '.join([recipe['title'], recipe['category'], *recipe['tags'], *recipe['lines']])
        words = dict.fromkeys(text.replace('`', '').lower().split())
        index[recipe['id']] = ' '.join(word for word in words if word.strip('#-'))
    body = json.dumps(index, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    try:
        s3.put_object(Bucket=BUCKET_NAME, Key=SEARCH_INDEX_FILE_NAME, Body=body, ContentType='application/json')
    except ClientError as e:
        print(f'ERROR: could not write {SEARCH_INDEX_FILE_NAME}, so search will only match titles: {e}')
    return f'{SEARCH_INDEX_FILE_NAME}?v={hashlib.md5(body).hexdigest()[:8]}'


def generate_pages(recipes):
    """Writes <path>/index.html for each recipe that has a path, and deletes the pages of paths no longer used.

    A page that can't be written is logged and skipped, because the main page matters more."""
    paths = []
    for recipe in recipes:
        if not recipe['page']:
            continue
        path = recipe['page']['path']
        if path in paths:
            print(f'{recipe["key"]}: ignoring the path {path!r}, because another recipe already uses it')
            recipe['page'] = None
            continue
        paths.append(path)
        try:
            s3.put_object(
                Bucket=BUCKET_NAME,
                Key=f'{path}/index.html',
                Body=render_page(recipe).encode('utf-8'),
                ContentType='text/html; charset=utf-8',
            )
        except ClientError as e:
            print(f'ERROR: could not write the page {path}: {e}')
            recipe['page'] = None

    try:
        previous = []
        if 'Contents' in s3.list_objects_v2(Bucket=BUCKET_NAME, Prefix=PAGES_FILE_NAME):
            previous = json.loads(s3.get_object(Bucket=BUCKET_NAME, Key=PAGES_FILE_NAME)['Body'].read())
        for path in previous:
            if path not in paths and PATH_RE.fullmatch(path):
                print(f'Deleting the page {path}, because no recipe uses it any more')
                s3.delete_object(Bucket=BUCKET_NAME, Key=f'{path}/index.html')
        if previous != paths:
            s3.put_object(Bucket=BUCKET_NAME, Key=PAGES_FILE_NAME, Body=json.dumps(paths).encode('utf-8'))
    except ClientError as e:
        print(f'ERROR: could not clean up old pages: {e}')


def generate_sitemap(recipes):
    """Lists the recipe pages for search engines. The main page is left out on purpose."""
    body = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
    for recipe in recipes:
        if recipe['page']:
            body += f'  <url><loc>{SITE_URL}/{recipe["page"]["path"]}/</loc></url>\n'
    body += '</urlset>\n'
    try:
        s3.put_object(
            Bucket=BUCKET_NAME, Key=SITEMAP_FILE_NAME, Body=body.encode('utf-8'), ContentType='application/xml'
        )
    except ClientError as e:
        print(f'ERROR: could not write {SITEMAP_FILE_NAME}: {e}')


def render_page(recipe):
    page = recipe['page']
    title = escape(recipe['title'])
    image = '/' + quote(page['image']) if page['image'] else ''
    url = f'{SITE_URL}/{page["path"]}/'
    servings = escape(recipe['servings'])

    facts = f'<li>{ICONS["servings"]}<span><span originalvalue="{servings}" class="quantity">{servings}</span> servings</span></li>'
    if page['time']:
        facts += f'<li>{ICONS["time"]}<span>{escape(page["time"])}</span></li>'
    if page['calories']:
        unit = ' calories' if re.fullmatch(r'[\d.,]+', page['calories']) else ''
        facts += f'<li>{ICONS["calories"]}<span>{escape(page["calories"])}{unit}</span></li>'


    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'recipe_page.html'), encoding='utf-8') as f:
        template = Template(f.read())
    return template.substitute(
        title=title,
        description=escape(page['subtitle']) or f'{title} recipe from Ellis Recipes',
        url=url,
        theme=render_theme(page['color']),
        structured_data=render_structured_data(recipe, url, image),
        social_image=f'<meta property="og:image" content="{SITE_URL}{image}">' if image else '',
        image=image or '/img/recipe-placeholder.svg',
        image_alt=title if image else '',
        subtitle=f'<p class="subtitle">{escape(page["subtitle"])}</p>' if page['subtitle'] else '',
        facts=facts,
        servings=servings,
        markdown_url='/' + quote(recipe['key']),
        recipe=render_sections(recipe['lines']),
        blog=render_blog(page['blog']),
    )


def render_theme(color):
    """Shades of a recipe's own color, in place of the red ones in recipe-page.css.

    They are worked out here because KaiOS can't do it in CSS."""
    if not color:
        return ''
    digits = color[1:] if len(color) == 7 else ''.join(digit * 2 for digit in color[1:])
    hue, lightness, saturation = colorsys.rgb_to_hls(*(int(digits[i:i + 2], 16) / 255 for i in (0, 2, 4)))

    def shade(new_lightness, strength=1.0):
        return colorsys.hls_to_rgb(hue, new_lightness, saturation * strength)

    background = shade(0.985, 0.9)
    pale = shade(0.96, 0.8)
    # It's used for small text, and behind the white symbols of the buttons, so a light color is darkened
    while contrast(shade(lightness), pale) < 4.5:
        lightness -= 0.01
    shades = {
        'accent': shade(lightness),
        'heading': shade(min(lightness, 0.15), 0.9),
        'line': shade(0.75, 0.55),
        'light': shade(0.875, 0.65),
        'pale': pale,
        'background': background,
        'text': shade(0.11, 0.4),
    }
    css = ' '.join(
        f'--{name}: #{"".join(f"{round(part * 255):02x}" for part in rgb)};' for name, rgb in shades.items()
    )
    return f'<style>:root {{ {css} }}</style>'


def contrast(a, b):
    """How readable one color is on another, from 1 to 21. Text should have at least 4.5."""
    def luminance(rgb):
        parts = [part / 12.92 if part <= 0.03928 else ((part + 0.055) / 1.055) ** 2.4 for part in rgb]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    darker, lighter = sorted((luminance(a), luminance(b)))
    return (lighter + 0.05) / (darker + 0.05)


def render_structured_data(recipe, url, image):
    """The recipe as schema.org JSON-LD, which search engines use to show its photo, time and calories.

    https://developers.google.com/search/docs/appearance/structured-data/recipe"""
    if not image:
        return ''  # Google reports a recipe without one as an error
    page = recipe['page']
    data = {
        '@context': 'https://schema.org',
        '@type': 'Recipe',
        'name': recipe['title'],
        'url': url,
        'image': [SITE_URL + image],
        'author': {'@type': 'Person', 'name': AUTHOR},
        'description': page['subtitle'],
        'recipeYield': f'{recipe["servings"]} servings',
        'recipeCategory': recipe['category'],
        'keywords': ', '.join(recipe['tags']),
        'totalTime': iso_duration(page['time']),
    }
    calories = re.match(r'[\d.,]+', page['calories'])
    if calories:
        data['nutrition'] = {'@type': 'NutritionInformation', 'calories': f'{calories.group(0)} calories'}

    ingredients = []
    instructions = []
    for kind, _, lines in split_sections(recipe['lines']):
        steps = instructions
        for line in lines:
            text = line.strip('- ').replace('`', '')
            if kind == 'ingredients' and line.startswith('-'):
                ingredients.append(text)
            elif kind == 'directions' and line.startswith('#'):
                steps = []
                name = line.strip('# ').rstrip(':')
                instructions.append({'@type': 'HowToSection', 'name': name, 'itemListElement': steps})
            elif kind == 'directions':
                steps.append({'@type': 'HowToStep', 'text': text})
    data['recipeIngredient'] = ingredients
    data['recipeInstructions'] = instructions

    data = {name: value for name, value in data.items() if value}
    # A "</script>" in a recipe must not end the script
    return '<script type="application/ld+json">' + json.dumps(data, ensure_ascii=False).replace('<', '\\u003c') + '</script>'


def iso_duration(text):
    """'2 hours 30 minutes' as 'PT150M', or '' if it isn't understood."""
    units = {'d': 1440, 'h': 60, 'm': 1}
    parts = re.findall(r'(\d+(?:\.\d+)?)\s*(days?|hours?|hrs?|h|minutes?|mins?|m)\b', text.lower())
    leftover = re.sub(r'(\d+(?:\.\d+)?)\s*(days?|hours?|hrs?|h|minutes?|mins?|m)\b|\band\b|[\s,.]', '', text.lower())
    if not parts or leftover:
        return ''
    return f'PT{round(sum(float(number) * units[unit[0]] for number, unit in parts))}M'


ICONS = {
    'servings': '<svg viewBox="0 0 24 24"><path d="M5 2v6a2.5 2.5 0 0 0 5 0V2M7.5 2v20M17 13V2c-2.5 1.5-3.5 5-3.5 11H17v9"/></svg>',
    'time': '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/></svg>',
    'calories': '<svg viewBox="0 0 24 24"><path d="M12 2c1 4 7 7 7 13a7 7 0 0 1-14 0c0-3 1.5-5 3-6 0 2 1 3 2 3 2-2 1-7 2-10z"/></svg>',
}


def split_sections(lines):
    """The recipe's '## ' sections, as (kind, heading, lines)."""
    sections = []
    for line in lines:
        if line.startswith('## '):
            heading = line.strip('# ')
            name = heading.lower()
            if name.startswith('ingredients'):
                kind = 'ingredients'
            elif re.match(r'(directions|instructions|steps|method)\b', name):
                kind = 'directions'
            elif re.match(r'(recipe )?notes?\b', name):
                kind = 'notes'
            else:
                kind = 'other'
            sections.append((kind, heading, []))
        else:
            if not sections:
                sections.append(('other', '', []))
            sections[-1][2].append(line)
    return sections


def render_sections(lines):
    """The recipe's '## ' sections, with ingredients beside directions if it has both."""
    html = []
    for kind, heading, section_lines in split_sections(lines):
        content = f'<h2>{escape(heading)}</h2>' if heading else ''
        content += render_lines(section_lines, 'ol' if kind == 'directions' else 'ul')
        html.append((kind, f'<section class="{kind}">{content}</section>'))

    kinds = [kind for kind, _ in html]
    if 'ingredients' not in kinds or 'directions' not in kinds:
        return ''.join(section for _, section in html)
    ingredients = ''.join(section for kind, section in html if kind == 'ingredients')
    directions = ''.join(section for kind, section in html if kind == 'directions')
    rest = [(i, section) for i, (kind, section) in enumerate(html) if kind not in ('ingredients', 'directions')]
    # Things like equipment and prep stay above the directions if that's where they were written
    before = ''.join(section for i, section in rest if i < kinds.index('directions'))
    after = ''.join(section for i, section in rest if i > kinds.index('directions'))
    return f'{before}<div class="columns"><div class="left">{ingredients}</div><div class="right">{directions}</div></div>{after}'


def render_lines(lines, list_tag):
    """The same line rules as formatRecipe in s3/js/recipe-tools.js, which formats the cards."""
    html = ''
    in_list = False
    for line in lines:
        is_item = line.startswith('-')
        if in_list and not is_item:
            html += f'</{list_tag}>'
        elif is_item and not in_list:
            html += f'<{list_tag}>'
        in_list = is_item
        if line.startswith('### '):
            html += f'<h3>{escape(line.strip("# "))}</h3>'
        elif line.startswith('#### '):
            html += f'<h4>{escape(line.strip("# "))}</h4>'
        else:
            text = escape(line.strip('- ') if is_item else line)
            text = re.sub(r'`([0-9/\.\s]+)`', r'<span originalvalue="\1" class="quantity">\1</span>', text)
            html += f'<li>{text}</li>' if is_item else f'<p>{text}</p>'
    return html + (f'</{list_tag}>' if in_list else '')


def render_blog(key):
    if not key:
        return ''
    try:
        text = s3.get_object(Bucket=BUCKET_NAME, Key=key)['Body'].read().decode('utf-8')
    except ClientError as e:
        print(f'ERROR: could not read {key}, so its page has no blog section: {e}')
        return ''
    html = ''
    paragraph = []
    list_tag = ''
    for line in [*COMMENT_RE.sub('', text).splitlines(), '']:
        line = line.strip()
        heading = re.match(r'(#{1,6})\s+(.*)', line)
        item = re.match(r'([-*+]|\d+[.)])\s+(.*)', line)
        if paragraph and (heading or item or not line):
            html += f'<p>{render_inline(" ".join(paragraph))}</p>'
            paragraph = []
        tag = ('ol' if item.group(1)[0].isdigit() else 'ul') if item else ''
        if list_tag and tag != list_tag and line:
            html += f'</{list_tag}>'
            list_tag = ''
        if heading:
            level = min(len(heading.group(1)) + 1, 6)
            html += f'<h{level}>{render_inline(heading.group(2).rstrip("# "))}</h{level}>'
        elif item:
            if not list_tag:
                html += f'<{tag}>'
                list_tag = tag
            html += f'<li>{render_inline(item.group(2))}</li>'
        elif line:
            paragraph.append(line)
    if list_tag:
        html += f'</{list_tag}>'
    return f'<section class="blog">{html}</section>' if html else ''


def render_inline(text):
    """Images, links, bold and italic in a line of a blog post."""
    # Images and links are set aside while bold and italic are done, because addresses can contain * and _
    kept = []

    def keep(html):
        kept.append(html)
        return f'\x00{len(kept) - 1}\x00'

    def address(url):
        if re.match(r'(https?://|mailto:|/|#)', url, re.IGNORECASE):
            return url
        return '#' if re.match(r'[^/?#]*:', url) else '/' + url  # e.g. img/a.jpg, since pages are in a folder

    text = escape(text.replace('\x00', ''))
    text = re.sub(r'!\[([^\]]*)\]\(([^)\s]+)\)', lambda m: keep(f'<img src="{address(m[2])}" alt="{m[1]}">'), text)
    text = re.sub(
        r'\[([^\]]+)\]\(([^)\s]+)\)', lambda m: keep(f'<a href="{address(m[2])}">') + m[1] + keep('</a>'), text
    )
    text = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', r'<strong>\1</strong>', text)
    text = re.sub(r'(?<![\w*])([*_])(?=\S)(.+?)(?<=\S)\1(?![\w*])', r'<em>\2</em>', text)
    return re.sub('\x00(\\d+)\x00', lambda m: kept[int(m[1])], text)


def does_s3_file_exist(bucket: str, key: str):
    return 'Contents' in s3.list_objects_v2(Bucket=BUCKET_NAME, Prefix=PROCESSING_FILE_NAME)


def write_processing_file(bucket: str):
    s3.put_object(
        Bucket=bucket, 
        Key=PROCESSING_FILE_NAME,
        Body='',
    )



def delete_processing_file(bucket: str):
    s3.delete_object(
        Bucket=bucket, 
        Key=PROCESSING_FILE_NAME,
    )
