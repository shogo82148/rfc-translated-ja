#!/usr/bin/env python
# based on https://github.com/ietf-tools/xml2rfc

import calendar
import json
import os
import re
import sys

import xml2rfc
import lxml
import lxml.etree
from lxml.html import html_parser
from lxml.html.builder import ElementMaker

from xml2rfc.util.name import ( full_author_name_expansion, short_author_role,
                                ref_author_name_first, ref_author_name_last, 
                                short_author_name_set, full_author_name_set,
                                short_org_name_set, full_org_name, )
from xml2rfc.util.unicode import expand_unicode_element

build = ElementMaker(makeelement=html_parser.makeelement)

def wrap_ascii(tag, name, ascii, role='', classes=None):
    """Build a tag containing a name optionally formatted to show its ascii representation"""
    role = ('','') if role in ['',None] else (', ', role)
    if ascii:
        e = build(tag,
                build.span(name, {'class': 'non-ascii'}),
                ' (',
                build.span(ascii, {'class': 'ascii'}),
                ')',
                *role
            )
    else:
        e = build(tag, name, *role)
    if classes:
        e.set('class', classes)
    return e

def postal_lines(postal):
    """Build div elements for each line of a <postal> address, similar to xml2rfc's HTML output"""
    def text_of(e):
        return clean_text(''.join(e.itertext())).strip() if e is not None else ''

    def span(e, cls):
        s = build.span(text_of(e))
        s.set('class', cls)
        return s

    lines = []
    postal_line = [ e for e in postal.findall('postalLine') if text_of(e) ]
    if postal_line:
        for e in postal_line:
            lines.append(build.div(span(e, 'extended-address')))
        return lines

    for tag, cls in (('extaddr', 'extended-address'), ('street', 'street-address'), ('pobox', 'post-office-box')):
        for e in postal.findall(tag):
            if text_of(e):
                lines.append(build.div(span(e, cls)))

    # 市区町村・州・郵便番号は "City, Region Code" の形で 1 行にまとめる
    parts = []
    for tag, cls, sep in (('city', 'locality', ''), ('region', 'region', ', '), ('code', 'postal-code', ' ')):
        e = postal.find(tag)
        if text_of(e):
            parts.append((sep if parts else '', span(e, cls)))
    if parts:
        div = build.div()
        for sep, s in parts:
            if sep:
                if len(div):
                    div[-1].tail = sep
            div.append(s)
        lines.append(div)

    country = postal.find('country')
    if text_of(country):
        lines.append(build.div(span(country, 'country-name')))
    return lines

_KEYPAD = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', '22233344455566677778889999')

def tel_uri(number):
    """Convert a displayed phone number to the body of a tel: URI (RFC 3966).

    The national trunk prefix "(0)" after an international number is dropped,
    and an extension such as "x2517" or "ext 8550" becomes ";ext=2517".
    """
    ext = None
    m = re.search(r',?\s*(?:x|ext\.?|extension)\s*(\d+)\s*$', number, re.IGNORECASE)
    if m:
        ext = m.group(1)
        number = number[:m.start()]
    if number.lstrip().startswith('+'):
        number = re.sub(r'\(\s*0\s*\)', '', number)
    # vanity number such as "1-800-66-MERIT": letters on the keypad become digits
    # (letters inside parentheses, such as "(w)" or "(DSN)", are annotations)
    number = re.sub(r'\([^)]*\)|[A-Z]{3,}', lambda m: m.group(0) if m.group(0).startswith('(')
                    else m.group(0).translate(_KEYPAD), number)
    uri = re.sub(r'[^0-9+]', '', number)
    if ext:
        uri += ';ext=' + ext
    return uri

def clean_text(s):
    """Replace internal use code points and various other special code points with plain equivalents"""
    # spaces
    s = re.sub(r'[\u00a0\u2028]', ' ', s)
    # hyphens
    s = s.replace(r'\u2011', '-')
    # zero-width
    s = re.sub(r'[\u200B\u2060\ue060]', '', s)
    return s.strip()

###### date time utils #####

def normalize_month(month):
    for i, m in enumerate(calendar.month_name):
        if m and m.lower().startswith(month.lower()):
            month = '%02d' % (i)
    return month

def extract_date(e):
    day = e.get('day')
    month = e.get('month')
    year = e.get('year')

    if year:
        year = int(year)
    if month:
        if not month.isdigit():
            month = normalize_month(month)
        month = int(month)
    if day:
        day = int(day)
    return year, month, day

def format_date_iso(year, month, day):
    if   year and month and day:
        return '%4d-%02d-%02d' % (year, month, day)
    elif year and month:
        return '%4d-%02d' % (year, month)
    elif year:
        return '%4d' % (year)

def format_date(year, month, day):
    if month:
        month = calendar.month_name[month]
        if day:
            date = '%s %s, %s' % (month, day, year)
        else:
            date = '%s %s' % (month, year)
    elif year:
        date = '%s' % year
    else:
        date = ''
    return date

def id_for_pn(pn):
    """Convert a pn to an HTML element ID"""
    if HtmlWriter.is_appendix(pn):
        _, num, para = HtmlWriter.split_pn(pn)
        frag = 'appendix-%s' % num.title()
        if para is None or len(para) == 0:
            return frag
        else:
            return '%s-%s' % (frag, para)
    # not an appendix
    return pn

# <ol> の type 属性のうち、書式文字列でないもの
OL_SIMPLE_TYPES = {'1': '%d.', 'a': '%c.', 'A': '%C.', 'i': '%i.', 'I': '%I.'}

def to_alpha(n):
    s = ''
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(ord('a') + r) + s
    return s

def to_roman(n):
    s = ''
    for value, numeral in ((1000, 'm'), (900, 'cm'), (500, 'd'), (400, 'cd'), (100, 'c'), (90, 'xc'),
                           (50, 'l'), (40, 'xl'), (10, 'x'), (9, 'ix'), (5, 'v'), (4, 'iv'), (1, 'i')):
        while n >= value:
            s += numeral
            n -= value
    return s

def format_ol_counter(fmt, n, parent=''):
    """RFC 7991 の <ol type> の書式文字列 (%d, %c, %C, %i, %I, %p, %%) で番号を作る"""
    conv = {'d': str(n), 'c': to_alpha(n), 'C': to_alpha(n).upper(),
            'i': to_roman(n), 'I': to_roman(n).upper(), 'p': parent, '%': '%'}
    return re.sub(r'%([dcCiIp%])', lambda m: conv[m.group(1)], fmt)

def ol_html_type(labels, prefer=None):
    """番号の列が HTML の <ol type> で表せるなら (type, start) を、表せないなら (None, None) を返す

    "i." のように英字とローマ数字のどちらとも読める場合は、prefer (<ol> の type 属性) を優先する。
    """
    if not labels:
        return '1', 1
    m = re.fullmatch(r'([0-9a-zA-Z]+)\.', labels[0])
    if not m:
        return None, None
    candidates = [('1', str), ('a', to_alpha), ('A', lambda n: to_alpha(n).upper()),
                  ('i', to_roman), ('I', lambda n: to_roman(n).upper())]
    candidates.sort(key=lambda c: c[0] != prefer)
    for html_type, conv in candidates:
        for start in range(1, 200):
            if conv(start) == m.group(1):
                break
        else:
            continue
        if all(label == conv(start + i) + '.' for i, label in enumerate(labels)):
            return html_type, start
    return None, None

def css_string(s):
    return s.replace('\\', '\\\\').replace('"', '\\"')

def indent_chars(x, default):
    """<ul>/<ol>/<dl> の indent 属性の文字数を返す。数値でなければ default を返す"""
    indent = x.get('indent')
    if indent is not None and indent.isdigit():
        return int(indent)
    return default

def indent_length(chars):
    """indent 属性の文字数を CSS の長さにする（xml2rfc の HTML 出力と同じく 1 文字を 0.5em とする）"""
    return '%gem' % (chars * 0.5)

class HtmlWriter:
    def __init__(self, xmlrfcEN, xmlrfcJA, metadata):
        self.root_en = xmlrfcEN.getroot()
        self.root_ja = xmlrfcJA.getroot()
        self.metadata = metadata
        self.refname_mapping = self.get_refname_mapping()
        self.id_counts = {}
        self.pn_ids = set()
        self.ol_groups = {}
        self.li_marker = None
        # 図の aria-label にするキャプション文字列（figure 要素 → 文字列）
        self.figure_labels = {}
        # 英語側のソースコードの本文（pn → 本文）
        self.sourcecode_en = dict(
            (e.get('pn'), e.text or '')
            for e in self.root_en.iter('sourcecode') if e.get('pn'))

    def unique_id(self, value):
        if value is None:
            return None
        key = str(value)
        if len(key) == 0:
            return None

        count = self.id_counts.get(key, 0)
        self.id_counts[key] = count + 1
        if count == 0:
            return key
        return '%s-%d' % (key, count)

    # 参考文献リスト
    def get_refname_mapping(self):
        reflist = self.root_en.xpath('.//references/reference|.//references/referencegroup')
        if self.root_en.get('symRefs', 'true') == 'true':
            refname_mapping = dict( (e.get('anchor'), e.get('anchor')) for e in reflist )
        else:
            refname_mapping = (dict( (e.get('anchor'), str(i+1)) for i,e in enumerate(reflist) ))
        refname_mapping.update(dict( (e.get('target'), e.get('to')) for e in self.root_en.xpath('.//displayreference') ))
        return refname_mapping

    def html_tree(self):
        html_tree = self.render(None, self.root)
        return html_tree

    def html(self, html_tree=None):
        if html_tree is None:
            html_tree = self.html_tree()
        html = lxml.etree.tostring(html_tree, method='html', encoding='unicode', pretty_print=True, doctype="<!DOCTYPE html>")
        return html

    def write(self, rfc_number):
        html_tree = self.render(None, self.root_en, self.root_ja)
        with open("docs/rfc%s.html" % (rfc_number,), 'w', encoding='utf-8') as file:
            text = self.html(html_tree)
            file.write(text)

    def rfc_link(self, name):
        """RFC 番号（例: "RFC9329"）を表す要素を作る。

        対訳（src/ja/rfcN.xml）があれば rfcN.html へのリンクに、なければテキストにする。
        """
        m = re.fullmatch(r'RFC0*(\d+)', name)
        if m:
            number = m.group(1)
            root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if os.path.exists(os.path.join(root_dir, 'src', 'ja', 'rfc%s.xml' % (number,))):
                a = build('a', href='rfc%s.html' % (number,))
                a.text = name
                return a
        span = build('span')
        span.text = name
        return span

    def metadata_to_html(self):
        external_metadata = build('div', id='external-metadata')

        external_updates = build('dl', id='external-updates')
        external_metadata.append(external_updates)

        # ステータス
        status = self.metadata.get('status')
        if status:
            dt = build('dt')
            dt.text = 'ステータス:'
            external_updates.append(dt)
            dd = build('dd')
            dd.text = status
            external_updates.append(dd)

        # STD・BCP・FYI の番号（例: STD 66）
        for series_id in self.metadata.get('is_also') or []:
            m = re.fullmatch(r'(STD|BCP|FYI)0*(\d+)', series_id)
            if not m:
                continue
            series, number = m.group(1), m.group(2)
            dt = build('dt')
            dt.text = '%s:' % (series,)
            external_updates.append(dt)
            dd = build('dd')
            a = build('a', href='https://www.rfc-editor.org/info/%s%s' % (series.lower(), number))
            a.text = number
            dd.append(a)
            external_updates.append(dd)

        # 発行日
        pub_date = self.metadata.get('pub_date')
        if pub_date:
            dt = build('dt')
            dt.text = '発行日:'
            external_updates.append(dt)
            dd = build('dd')
            # "June 2022" や "1 April 1998" の形式
            m = re.fullmatch(r'(?:(\d{1,2}) )?([A-Za-z]+) (\d{4})', pub_date.strip())
            if m and normalize_month(m.group(2)).isdigit():
                day = int(m.group(1)) if m.group(1) else None
                month = int(normalize_month(m.group(2)))
                year = int(m.group(3))
                time = build('time', datetime=format_date_iso(year, month, day))
                if day:
                    time.text = '%d年%d月%d日' % (year, month, day)
                else:
                    time.text = '%d年%d月' % (year, month)
                dd.append(time)
            else:
                dd.text = pub_date
            external_updates.append(dd)

        # 更新
        updates = self.metadata.get('updates')
        if updates and len(updates) > 0:
            dt = build('dt')
            dt.text = '更新:'
            external_updates.append(dt)
            dd = build('dd')
            for u in updates:
                a = build('span')
                a.text = u
                a.tail = ', '
                dd.append(a)
            a.tail = None
            external_updates.append(dd)

        # 廃止
        obsoletes = self.metadata.get('obsoletes')
        if obsoletes and len(obsoletes) > 0:
            dt = build('dt')
            dt.text = '廃止:'
            external_updates.append(dt)
            dd = build('dd')
            for o in obsoletes:
                a = build('span')
                a.text = o
                a.tail = ', '
                dd.append(a)
            a.tail = None
            external_updates.append(dd)

        # 原文へのリンク
        dt = build('dt')
        dt.text = '原文:'
        external_updates.append(dt)
        dd = build('dd')
        a = build('a', href='https://www.rfc-editor.org/rfc/rfc%s.html' % (self.root_en.get('number'),))
        a.text = "RFC %s" % (self.root_en.get('number'),)
        dd.append(a)
        external_updates.append(dd)

        # Datatrackerへのリンク
        dt = build('dt')
        dt.text = 'その他の情報:'
        external_updates.append(dt)
        dd = build('dd')
        a = build('a', href='https://datatracker.ietf.org/doc/rfc%s' % (self.root_en.get('number'),))
        a.text = "Datatracker"
        a.tail = '|'
        dd.append(a)
        a = build('a', href='https://www.rfc-editor.org/info/rfc%s' % (self.root_en.get('number'),))
        a.text = "Info page"
        dd.append(a)
        external_updates.append(dd)

        # 廃止されたRFCへのリンク
        obsoleted_by = self.metadata.get('obsoleted_by')
        if obsoleted_by and len(obsoleted_by) > 0:
            div = build('div', id='obsoleted-by')
            div.text = 'このRFCは廃止されました。後継は'
            for o in obsoleted_by:
                a = self.rfc_link(o)
                a.tail = ', '
                div.append(a)
            a.tail = 'です。'
            external_metadata.append(div)

        # 更新されたRFCへのリンク
        updated_by = self.metadata.get('updated_by')
        if updated_by and len(updated_by) > 0:
            div = build('div', id='updated-by')
            div.text = 'このRFCは更新されました。更新内容は'
            for u in updated_by:
                a = self.rfc_link(u)
                a.tail = ', '
                div.append(a)
            a.tail = 'です。'
            external_metadata.append(div)

        return external_metadata


    def render(self, h, en, ja):
        res = None
        if en.tag != ja.tag:
            raise NameError('tag name not match')

        if en.tag in (lxml.etree.PI, lxml.etree.Comment):
            tail = en.tail if en.tail and en.tail.strip() else ''
            if len(h):
                last = h[-1]
                last.tail = (last.tail or '') + tail
            else:
                h.text = (h.text or '') + tail
        else:
            func_name = "render_%s" % (en.tag.lower(),)
            func = getattr(self, func_name, None)
            if func == None:
                func = self.default_renderer
            res = func(h, en, ja)
        return res

    def render1(self, h, x):
        res = None

        if x.tag in (lxml.etree.PI, lxml.etree.Comment):
            tail = x.tail if x.tail and x.tail.strip() else ''
            if len(h):
                last = h[-1]
                last.tail = (last.tail or '') + tail
            else:
                h.text = (h.text or '') + tail
        else:
            func_name = "render1_%s" % (x.tag.lower(),)
            func = getattr(self, func_name, None)
            if func == None:
                func = self.default_renderer1
            res = func(h, x)
            self.set_pn_id(res, x)
        return res

    def set_pn_id(self, res, x):
        """xref の参照先となる pn に対応する ID (pn-lang) を付与する"""
        pn = x.get('pn')
        if not pn or x.tag in ('section', 'references', 'table', 'name'):
            return
        if not isinstance(res, lxml.etree._Element) or not isinstance(res.tag, str):
            return
        pn_id = '%s-%s' % (pn, self.lang)
        # 原文 XML で pn が重複している場合は最初の要素にのみ付与する
        if pn_id in self.pn_ids:
            return
        self.pn_ids.add(pn_id)
        if res.get('id') is None:
            res.set('id', pn_id)
        elif res.get('id') != pn_id:
            span = build('span', id=pn_id)
            span.tail = res.text
            res.text = None
            res.insert(0, span)

    def default_renderer(self, h, en, ja):
        return h

    def render_rfc(self, h, en, ja):
        self.part = 'rfc'

        # Root Element
        html = h if h != None else build('html')
        html.set('lang', 'ja')
        self.html_root = html

        # <head> Element
        head = build('head')
        html.append(head)

        # 文字コードの指定
        head.append(build('meta', charset='utf-8'))
        head.append(build('meta', name='viewport', content='initial-scale=1.0'))

        # タイトル
        title = ja.find('./front/title')
        text = ' '.join(title.itertext())
        text = ("RFC %s: " % en.get('number')) + text + "（日本語訳）"
        title = build('title')
        title.text = text
        head.append(title)

        # CSS へのリンク
        # docs/xml2rfc-ja.css は make で data/xml2rfc-ja.css からコピーされる
        head.append(build('link', rel='stylesheet', href='xml2rfc-ja.css'))

        # <body> Element
        body = build('body')
        html.append(body)

        # 日本語訳の一覧へのリンク
        nav = build('nav', id='site-nav')
        a = build('a', href='index.html')
        a.text = 'RFC日本語訳の一覧'
        nav.append(a)
        body.append(nav)

        # メタデータのレンダリング
        metadata = self.metadata_to_html()
        if metadata != None:
            body.append(metadata)        

        contents = zip(
            [ en.find('front'), en.find('middle'), en.find('back') ],
            [ ja.find('front'), ja.find('middle'), ja.find('back') ],
        )
        for (c1, c2) in contents:
            if c1 == None or c2 == None:
                continue
            self.part = c1.tag
            self.render(body, c1, c2)

        return html

    def render_front(self, h, en, ja):
        for (c0, c1) in zip(en, ja):
            self.render(h, c0, c1)
        return h

    def render_title(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')
        rfc_number = self.root_en.get('number')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    def render_abstract(self, h, en, ja):
        # 原文に概要がない場合（TXT から生成した空の <abstract> など）は省略する
        if not any(isinstance(c.tag, str) for c in en):
            return h

        # 概要の見出しをレンダリング
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 見出しは文書タイトル（h1）の直下で、「このメモのステータス」などの
        # トップレベルのセクションと同じ h2 にする（xml2rfc の HTML 出力と同じ）

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        h2_en = build('h2')
        h2_en.text = 'Abstract'
        div_en.append(h2_en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        h2_ja = build('h2')
        h2_ja.text = '概要'
        div_ja.append(h2_ja)

        # 概要本文
        abstract = build('section')
        h.append(abstract)
        for (c0, c1) in zip(en, ja):
            self.render(abstract, c0, c1)
        return abstract

    # IESG Note などの <note>。見出しと本文を <section> と同様に対訳表示する
    def render_note(self, h, en, ja):
        return self.render_section(h, en, ja)

    def render_middle(self, h, en, ja):
        for (c0, c1) in zip(en, ja):
            self.render(h, c0, c1)
        return h

    def render_boilerplate(self, h, en, ja):
        for (c0, c1) in zip(en, ja):
            self.render(h, c0, c1)
        return h

    def render_toc(self, h, en, ja):
        for (c0, c1) in zip(en, ja):
            self.render(h, c0, c1)
        return h

    def render_section(self, h, en, ja):
        section = build('section')
        h.append(section)

        # セクション番号ベースのアンカー（互換性維持）
        pn = en.get('pn')
        section_id = id_for_pn(pn) if pn else None
        if section_id:
            section.append(build('span', id=section_id))

        # anchor ベースのアンカー（slug/xref 向け）
        anchor = en.get('anchor')
        if anchor and anchor != section_id:
            id_en = self.unique_id('%s-en' % anchor)
            section.append(build('span', id=id_en))
            id_ja = self.unique_id('%s-ja' % anchor)
            section.append(build('span', id=id_ja))

        for (c0, c1) in zip(en, ja):
            self.render(section, c0, c1)
        return section

    def render_name(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    def render_t(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 著者情報（Authors' Addresses など）
    def render_author(self, h, en, ja):
        # front の author はこのスクリプトでは個別表示しないため、空行生成を避ける
        if self.part == 'front':
            return h

        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 貢献者（Contributors）などのセクション直下の連絡先
    def render_contact(self, h, en, ja):
        return self.render_author(h, en, ja)

    def render_table(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 定義リスト
    def render_dl(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 順序なしリスト
    def render_ul(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 順序付きリスト
    def render_ol(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # ソースコード
    def render_sourcecode(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # アートワーク
    def render_artwork(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 図
    def render_figure(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 引用
    def render_blockquote(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 補足（注記など）
    def render_aside(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    # 文章の最後
    def render_back(self, h, en, ja):
        for (c0, c1) in zip(en, ja):
            self.render(h, c0, c1)
        return h

    # 参考文献
    def render_references(self, h, en, ja):
        parent = build('div')
        h.append(parent)
        parent.set('class', 'row')

        # 英語
        div_en = build('div', lang='en')
        div_en.set('class', 'col')
        parent.append(div_en)
        self.lang = 'en'
        self.render1(div_en, en)

        # 日本語
        div_ja = build('div', lang='ja')
        div_ja.set('class', 'col')
        parent.append(div_ja)
        self.lang = 'ja'
        self.render1(div_ja, ja)
        return h

    def default_renderer1(self, h, x):
        h.text = x.text
        return h

    def render1_name(self, h, x):
        p = x.getparent()
        if p.tag not in [ 'note', 'section', 'references' ]:
            return None

        # アンカー設定
        name_slug = x.get('slugifiedName') or None
        unique_name_slug = None
        if name_slug:
            name_slug += '-' + self.lang
            unique_name_slug = self.unique_id(name_slug)

        # 見出しレベル設定
        pn = p.get('pn')
        _, num, _ = self.split_pn(pn)
        num += '.'
        level = min([6, self.level_of_section_num(num) + 1])
        tag = 'h%d' % level

        header = build(tag, id=unique_name_slug, lang=self.lang)
        h.append(header)

        # xref の参照先となる pn ベースのアンカー
        pn_id = '%s-%s' % (pn, self.lang) if pn else None

        # セクション番号
        numbered = p.get('numbered')=='true'
        section_id = None
        if num and numbered:
            if self.is_appendix(pn) and self.is_top_level_section(num):
                # 日本語側は参照ラベルと同じく「付録A.」とする
                num = ('付録%s' if self.lang == 'ja' else 'Appendix %s') % num
            section_id = '%s-%s' % (id_for_pn(pn), self.lang)
            a_number = build('a', id=section_id, href='#%s'%section_id)
            a_number.set('class', 'section-number selfRef')
            a_number.text = num.title()
            a_number.tail = ' '
            header.append(a_number)
            self.pn_ids.add(section_id)
        if pn_id and pn_id not in self.pn_ids:
            self.pn_ids.add(pn_id)
            header.insert(0, build('span', id=pn_id))

        if unique_name_slug:
            a_title = build('a', href='#%s'%unique_name_slug)
            a_title.set('class', 'section-name selfRef')
        else:
            a_title = build('span')
        self.inline_text_renderer(a_title, x)
        header.append(a_title)
        return header

    # <p> の中に置けないブロック要素（<t> の子に来る可能性があるもの）
    BLOCK_IN_T = {'artwork', 'artset', 'sourcecode', 'figure', 'table',
                  'ul', 'ol', 'dl', 'blockquote', 'aside'}

    def render1_t(self, h, x):
        # ブロック要素を含む段落を <p> で出力すると、HTML の解析で <p> が
        # 直前に閉じられ、ID が空の段落を指してしまう。そのため <div> で出力する。
        if any(isinstance(c.tag, str) and c.tag.lower() in self.BLOCK_IN_T for c in x):
            p = build('div')
            p.set('class', 't')
        else:
            p = build('p')
        h.append(p)

        # 段落の anchor（xref の参照先）
        anchor = x.get('anchor')
        if anchor and anchor != x.get('pn'):
            span = build('span', id='%s-%s'%(anchor,self.lang))
            span.tail = x.text
            p.append(span)
        elif x.text:
            p.text = x.text
        for c in x:
            ret = self.render1(p, c)
        return p

    # <xref>
    # xref の本文（テキストと子要素）を h の末尾に追加する
    def render1_xref_content(self, h, x):
        text = (x.text or '').lstrip()
        if len(x) == 0:
            text = text.rstrip()
        if len(h):
            h[-1].tail = (h[-1].tail or '') + text
        else:
            h.text = (h.text or '') + text
        for c in x:
            self.render1(h, c)
        if len(x) and h[-1].tail:
            h[-1].tail = h[-1].tail.rstrip()

    def render1_xref(self, h, x):
        target  = x.get('target')
        format  = x.get('format')
        section = x.get('section')
        relative= x.get('relative')
        reftext = x.get('derivedContent', '') or x.text
        in_name = len(list(x.iterancestors('name'))) > 0
        content = ''.join(x.itertext()).strip()
        if not (section or relative):
            if format == 'none' and content:
                # 本文だけをリンクにする
                a = build('a', href='#%s-%s'%(target, self.lang))
                self.render1_xref_content(a, x)
                a.tail = x.tail
                h.append(a)
                return a
            elif target in self.refname_mapping and format != 'title':
                # 参考文献への参照
                # e.g. [RFCxxxx]
                # 本文がある場合は e.g. the text [RFCxxxx]
                span = build('span')
                h.append(span)
                if content and x.get('derivedContent'):
                    a0 = build('a', href='#%s-%s'%(target, self.lang))
                    self.render1_xref_content(a0, x)
                    span.append(a0)
                    a0.tail = '[' if self.lang == 'ja' else ' ['
                else:
                    span.text = '['
                a = build('a', href='#%s-%s'%(target, self.lang))
                span.append(a)
                a.text = reftext
                a.tail = ']'
                span.tail = x.tail
                return span
            else:
                # e.g. Table 1
                a = build('a', href='#%s-%s'%(target, self.lang))
                a.text = reftext
                # 本文のない参照（derivedContent="Section 2.6"、"Figure 1" など）は日本語側で訳語にする
                if self.lang == 'ja' and not content and reftext:
                    m = re.match(r'^(Section|Appendix|Figure|Table) (\S+)$', reftext)
                    if m:
                        a.text = self.section_label(m.group(1), m.group(2))
                    # e.g. Section 2, Paragraph 3, Item 4 → セクション2、第3段落、項目4
                    m = re.match(r'^(Section|Appendix) ([^,\s]+), Paragraph ([^,\s]+)(?:, Item ([^,\s]+))?$', reftext)
                    if m:
                        parts = [self.section_label(m.group(1), m.group(2)), self.ordinal_label('段落', m.group(3))]
                        if m.group(4):
                            # 訳文では「項目4」の書き方が多い
                            parts.append('項目%s' % m.group(4))
                        a.text = '、'.join(parts)
                # 日本語訳では format="title" の derivedContent に英語の見出しが残っていることがあるので、訳文を優先する
                use_content = self.lang == 'ja' and format == 'title' and content
                if use_content:
                    a.text = x.text
                if not x.get('derivedContent') or use_content:
                    # <xref>見出し<tt>...</tt></xref> のように子要素を含む場合
                    for c in x:
                        self.render1(a, c)
                if not ''.join(a.itertext()).strip() and len(a) == 0:
                    # 本文も生成ラベルもない参照（目次の format="none" など）は空のリンクを出さず、後続テキストだけを残す
                    tail = x.tail or ''
                    if len(h):
                        h[-1].tail = (h[-1].tail or '') + tail
                    else:
                        h.text = (h.text or '') + tail
                    return None
                a.tail = x.tail
                h.append(a)
                return a
        else:
            label = 'Section' if section[0].isdigit() else 'Appendix' if re.search(r'^[A-Z](\.|$)', section) else 'Part'
            section_text = self.section_label(label, section)
            link = x.get('derivedLink')
            format  = x.get('sectionFormat')
            exptext = ("%s " % x.text.strip()) if (x.text and x.text.strip()) else ''

            if format == 'of':
                span = build('span')
                h.append(span)
                span.tail = x.tail
                if self.lang == 'ja':
                    # e.g. [RFCxxxx]のSection x.y.z
                    # 本文がある場合は e.g. the text[RFCxxxx]のSection x.y.z
                    self.render1_xref_content(span, x)
                    if len(span):
                        span[-1].tail = (span[-1].tail or '') + '['
                    else:
                        span.text = (span.text or '') + '['
                    a1 = build('a', href='#%s-%s'%(target, self.lang))
                    a1.text = reftext
                    span.append(a1)
                    a1.tail = ']の'
                    a2 = build('a', href=link)
                    a2.text = section_text
                    span.append(a2)
                else:
                    # e.g. Section x.y.z of [RFCxxxx]
                    a1 = build('a', href=link)
                    span.append(a1)
                    a1.text = section_text
                    a1.tail = ' of '
                    # 本文がある場合は e.g. Section x.y.z of the text [RFCxxxx]
                    self.render1_xref_content(span, x)
                    span[-1].tail = (span[-1].tail or '') + (' [' if content else '[')
                    a2 = build('a', href='#%s-%s'%(target, self.lang))
                    span.append(a2)
                    a2.text = reftext
                    a2.tail = ']'
                return span
            elif format == 'comma':
                # See [RFC9999], Section 2.3
                span = build('span')
                h.append(span)
                span.text = '%s['%exptext
                a1 = build('a', href='#%s-%s'%(target, self.lang))
                a1.text = reftext
                a1.tail = '], '
                span.append(a1)
                a2 = build('a', href=link)
                a2.text = section_text
                span.append(a2)
                span.tail = x.tail
                return span
            elif format == 'parens':
                # e.g. [RFC9999] (Section 2.3)
                span = build('span')
                h.append(span)
                span.text = '%s['%exptext
                a1 = build('a', href='#%s-%s'%(target, self.lang))
                a1.text = reftext
                a1.tail = '] ('
                span.append(a1)
                a2 = build('a', href=link)
                a2.text = section_text
                a2.tail = ')'
                span.append(a2)
                span.tail = x.tail
                return span
            elif format == 'bare':
                # e.g. 2.3 (Protocol Overview)
                a = build('a', href=link)
                a.text = section
                if exptext or len(x):
                    span = build('span')
                    span.append(a)
                    a.tail = ' ('
                    a2 = build('a', href=link)
                    a2.text = exptext.strip()
                    for c in x:
                        self.render1(a2, c)
                    a2.tail = ')'
                    span.append(a2)
                    a = span
                a.tail = x.tail
                h.append(a)
                return a

            a = build('a', href='#%s-%s'%(target, self.lang))
            a.text = reftext
            a.tail = x.tail
            h.append(a)
            return a

    # セクション・図・表の参照ラベル（e.g. Section 2.6, Figure 1）
    # 日本語側では訳文の慣例に合わせて「セクション2.6」「付録A」「図1」「表1」とする。Part は訳語の慣例がないのでそのまま
    LABELS_JA = { 'Section': 'セクション', 'Appendix': '付録', 'Figure': '図', 'Table': '表' }

    def section_label(self, label, section):
        if self.lang == 'ja' and label in self.LABELS_JA:
            return '%s%s' % (self.LABELS_JA[label], section)
        return '%s %s' % (label, section)

    # 段落の番号（e.g. 第3段落）。1.8.1 のような入れ子の番号は「段落1.8.1」とする
    @staticmethod
    def ordinal_label(label, num):
        if num.isdigit():
            return '第%s%s' % (num, label)
        return '%s%s' % (label, num)

    # eref
    # <a href="https://..." class="eref">the text</a>
    def render1_eref(self, h, x):
        target = x.get('target')
        brackets = x.get('brackets') or 'none'
        if x.text:
            a = build('a', href=target)
            a.text = x.text
            a.tail = x.tail
            a.set('class', 'eref')
            h.append(a)
            return a
        else:
            if brackets == 'none':
                a = build('a', href=target)
                a.text = target
                a.tail = x.tail
                a.set('class', 'eref')
                span = build('span')
                span.append(a)
                h.append(span)
                return span
            elif brackets == 'angle':
                a = build('a', href=target)
                a.text = target
                a.set('class', 'eref')
                span = build('span')
                span.text = '<'
                span.tail = '>' + (x.tail or '')
                span.append(a)
                h.append(span)
                return span

    def render1_br(self, h, x):
        br = build('br')
        h.append(br)
        br.tail = x.tail
        return br

    # 表のレンダリング
    def render1_table(self, h, x):
        # 自己参照用のアンカー
        name = x.find('name')
        name_slug = None
        if name != None:
            name_slug = name.get('slugifiedName')
            if name_slug:
                h.append(build('span', id='%s-%s'%(name_slug,self.lang)))
        
        pn = x.get('pn')
        anchor = x.get('anchor')
        # anchor が pn と同じ場合は table 自身の ID と重複するので省略する
        if anchor and anchor != pn:
            h.append(build('span', id='%s-%s'%(anchor,self.lang)))

        # 幅の広い表が隣の言語の列にはみ出さないよう、横スクロールできるラッパーで囲む
        wrapper = build('div')
        wrapper.set('class', 'table-wrapper')
        h.append(wrapper)

        if pn:
            table = build('table', id='%s-%s'%(pn,self.lang))
        else:
            table = build('table')
        wrapper.append(table)

        if pn:
            # キャプション
            caption = build('caption')
            table.append(caption)
            a = build('a', href='#%s-%s'%(pn,self.lang))
            text = pn.split('-', 1)
            if len(text) == 2 and text[0] in ('table', 'figure'):
                # 原文で Figure と番号付けされた表（pn が figure-N）も、日本語側では「図N」にする
                a.text = self.section_label(text[0].title(), text[1])
            else:
                # 番号のない表（pn が section-... など）は従来どおり
                text[0] = text[0].title()
                a.text = ' '.join(text)
            a.set('class', 'selfRef')
            caption.append(a)
            if name != None and name_slug:
                a.tail = ':\n'
                aa = build('a', href='#%s-%s'%(name_slug,self.lang))
                aa.set('class', 'selfRef')
                caption.append(aa)
                self.inline_text_renderer(aa, name)
        elif name != None:
            # pn がない（番号のない）表は表題だけをキャプションに出す
            caption = build('caption')
            table.append(caption)
            if name_slug:
                aa = build('a', href='#%s-%s'%(name_slug,self.lang))
                aa.set('class', 'selfRef')
                caption.append(aa)
                self.inline_text_renderer(aa, name)
            else:
                self.inline_text_renderer(caption, name)
        for c in x:
            self.render1(table, c)
        return wrapper

    def render1_thead(self, h, x):
        thead = build('thead')
        h.append(thead)
        for c in x:
            self.render1(thead, c)
        return thead

    def render1_tbody(self, h, x):
        tbody = build('tbody')
        h.append(tbody)
        for c in x:
            self.render1(tbody, c)
        return tbody

    def render1_tfoot(self, h, x):
        tfoot = build('tfoot')
        h.append(tfoot)
        for c in x:
            self.render1(tfoot, c)
        return tfoot

    def render1_tr(self, h, x):
        tr = build('tr')
        h.append(tr)
        for c in x:
            self.render1(tr, c)
        return tr

    def render1_th(self, h, x):
        th = build('th')
        h.append(th)
        if x.get('align'):
            th.set('class', 'text-' + x.get('align'))
        if x.get('colspan'):
            th.set('colspan', x.get('colspan'))
        if x.get('rowspan'):
            th.set('rowspan', x.get('rowspan'))
        self.inline_text_renderer(th, x)
        return th

    def render1_td(self, h, x):
        td = build('td')
        h.append(td)
        if x.get('align'):
            td.set('class', 'text-' + x.get('align'))
        if x.get('colspan'):
            td.set('colspan', x.get('colspan'))
        if x.get('rowspan'):
            td.set('rowspan', x.get('rowspan'))
        self.inline_text_renderer(td, x)
        return td

    #　テレタイプテキスト
    def render1_tt(self, h, x):
        code = build('code')
        h.append(code)
        if x.text:
            code.text = x.text
        if x.tail:
            code.tail = x.tail
        for c in x:
            self.render1(code, c)
        return code

    # Unicode 文字
    def render1_u(self, h, x):
        span = build('span', {'class': 'unicode'})
        h.append(span)
        try:
            span.text = expand_unicode_element(x)
        except (RuntimeError, ValueError) as e:
            print('warning: failed to expand <u> element (pn=%s): %s' % (x.get('pn'), e), file=sys.stderr)
            span.text = x.text or ''
        if x.tail:
            span.tail = x.tail
        return span

    # 強調
    def render1_strong(self, h, x):
        strong = build('strong')
        h.append(strong)
        if x.text:
            strong.text = x.text
        if x.tail:
            strong.tail = x.tail
        for c in x:
            self.render1(strong, c)
        return strong

    def render1_em(self, h, x):
        em = build('em')
        h.append(em)
        if x.text:
            em.text = x.text
        if x.tail:
            em.tail = x.tail
        for c in x:
            self.render1(em, c)
        return em

    # 上付き文字
    def render1_sup(self, h, x):
        sup = build('sup')
        h.append(sup)
        if x.text:
            sup.text = x.text
        if x.tail:
            sup.tail = x.tail
        for c in x:
            self.render1(sup, c)
        return sup

    # 下付き文字
    def render1_sub(self, h, x):
        sub = build('sub')
        h.append(sub)
        if x.text:
            sub.text = x.text
        if x.tail:
            sub.tail = x.tail
        for c in x:
            self.render1(sub, c)
        return sub

    def render1_bcp14(self, h, x):
        bcp14 = build('span')
        h.append(bcp14)
        bcp14.set('class', 'bcp14')
        if x.text:
            bcp14.text = x.text
        if x.tail:
            bcp14.tail = x.tail
        for c in x:
            self.render1(bcp14, c)
        return bcp14

    def inline_text_renderer(self, h, x):
        h.text = x.text.lstrip() if x.text else ''
        children = list(x)
        if children:
            for c in children:
                self.render1(h, c)
            last = h[-1]
            last.tail = last.tail.rstrip() if last.tail else ''
        else:
            h.text = h.text.rstrip()
        h.tail = x.tail

    # 定義リスト
    def render1_dl(self, h, x):
        dl = build('dl')
        h.append(dl)
        classes = []
        # newline="true" は定義を用語の次の行から始める（既定の "false" は用語と同じ行に続ける）
        if x.get('newline') == 'true':
            classes.append('newline')
        if x.get('spacing') == 'compact':
            classes.append('compact')
        if classes:
            dl.set('class', ' '.join(classes))
        for c in x:
            self.render1(dl, c)
        return dl

    def render1_dt(self, h, x):
        dt = build('dt')
        h.append(dt)
        if x.get('anchor'):
            dt.set('id', '%s-%s' % (x.get('anchor'), self.lang))
        if x.text:
            dt.text = x.text
        if x.tail:
            dt.tail = x.tail
        for c in x:
            self.render1(dt, c)
        return dt

    def render1_dd(self, h, x):
        dd = build('dd')
        h.append(dd)
        # 親の <dl> の indent 属性の文字数だけ字下げする（既定は 3 文字）
        parent = x.getparent()
        if parent is not None and parent.tag == 'dl':
            dd.set('style', 'margin-left: %s' % indent_length(indent_chars(parent, 3)))
        if x.get('anchor'):
            dd.set('id', '%s-%s' % (x.get('anchor'), self.lang))
        if x.text:
            dd.text = x.text
        if x.tail:
            dd.tail = x.tail
        for c in x:
            self.render1(dd, c)
        return dd

    # リスト
    def render1_ul(self, h, x):
        ul = build('ul')
        h.append(ul)
        # empty="true" は記号なし。bare="true" は記号の幅を取らないことを表すが、
        # 記号は項目の左の余白に置くので、どちらも字下げは indent 属性の文字数で決まる
        # （bare は empty と組み合わせたときだけ有効。xml2rfc のテキスト出力と同じ解釈）
        classes = []
        if x.get('empty') == 'true':
            classes.append('empty')
            if x.get('bare') == 'true':
                classes.append('bare')
        if x.get('spacing') == 'compact':
            classes.append('compact')
        if classes:
            ul.set('class', ' '.join(classes))
        # indent の既定は記号 1 文字と空白 2 文字の 3 文字
        ul.set('style', 'padding-left: %s' % indent_length(indent_chars(x, 3)))
        for c in x:
            self.render1(ul, c)
        return ul

    def render1_ol(self, h, x):
        ul = build('ol')
        h.append(ul)
        items = [c for c in x if c.tag == 'li']
        labels = self.ol_labels(x, items)
        html_type, start = ol_html_type(labels, x.get('type'))
        if x.get('spacing') == 'compact':
            ul.set('class', 'compact')
        # indent="adaptive" は最も長い番号の文字数と空白 2 文字（xml2rfc のテキスト出力と同じ解釈）
        adaptive = max([len(label) for label in labels], default=1) + 2
        indent = x.get('indent') or '3'
        chars = int(indent) if indent.isdigit() else adaptive
        ul.set('style', 'padding-left: %s' % indent_length(chars))
        li_labels = {}
        if html_type is None:
            # "(a)" や "Step 1:" のような独自書式は、項目ごとに文字列のマーカーを指定する
            for c, label in zip(items, labels):
                li_labels[c] = label
        else:
            if html_type != '1':
                ul.set('type', html_type)
            if start != 1:
                ul.set('start', str(start))
        for c in x:
            if c in li_labels:
                self.li_marker = li_labels[c]
            self.render1(ul, c)
        return ul

    def ol_labels(self, x, items):
        """<ol> の各 <li> に表示する番号の文字列を返す"""
        # xml2rfc の prep 済み XML には derivedCounter があるので、それを優先する
        derived = [c.get('derivedCounter') for c in items]
        if items and all(derived):
            return derived

        fmt = x.get('type') or '1'
        fmt = OL_SIMPLE_TYPES.get(fmt, fmt)
        if '%' not in fmt:
            fmt = '%d.'
        start = x.get('start')
        group = x.get('group')
        key = (self.lang, group)
        if start is not None:
            n = int(start)
        elif group and key in self.ol_groups:
            n = self.ol_groups[key] + 1
        else:
            n = 1
        labels = []
        for i, c in enumerate(items):
            labels.append(derived[i] or format_ol_counter(fmt, n + i))
        if group:
            self.ol_groups[key] = n + len(items) - 1
        return labels

    def render1_li(self, h, x):
        li = build('li')
        marker = self.li_marker
        self.li_marker = None
        if marker is not None:
            li.set('style', 'list-style-type: "%s "' % css_string(marker))
        h.append(li)
        anchor = x.get('anchor')
        if anchor:
            li.append(build('span', id='%s-%s'%(anchor,self.lang)))
        if x.text:
            if len(li):
                li[-1].tail = x.text
            else:
                li.text = x.text
        if x.tail:
            li.tail = x.tail
        for c in x:
            self.render1(li, c)
        return li

    # ソースコード
    def render1_sourcecode(self, h, x):
        classes = 'sourcecode'
        lang = (x.get('type') or '').strip()
        if lang:
            classes += ' lang-%s' % re.sub(r'\s+', '-', lang)
        if len(x.text.split('\n')) > 50:
            classes += ' breakable'

        div = build('div')
        div.set('class', classes)
        code_lang = self.sourcecode_lang(x)
        if code_lang:
            div.set('lang', code_lang)
        div.tail = x.tail
        h.append(div)
        # anchor が pn と同じ場合は set_pn_id で div 自身に付く ID と重複するので省略する
        anchor = x.get('anchor')
        if anchor and anchor != x.get('pn'):
            div.append(build('span', id='%s-%s'%(anchor,self.lang)))
        # markers="true" のときは <CODE BEGINS>/<CODE ENDS> の行を表示する。
        # コードをコピーしたときに含まれないよう、<pre> の外に置く。
        markers = x.get('markers') == 'true'
        if markers:
            begin = '<CODE BEGINS>'
            name = (x.get('name') or '').strip()
            if name:
                begin += ' file "%s"' % name
            div.append(build('div', begin, **{'class': 'code-marker'}))
        pre = build('pre')
        pre.text = x.text
        self.set_scrollable_attrs(pre, x, 'Source code', 'ソースコード')
        div.append(pre)
        if markers:
            div.append(build('div', '<CODE ENDS>', **{'class': 'code-marker'}))
        return div

    def sourcecode_lang(self, x):
        """ソースコードの言語（lang 属性の値）を返す。

        英語側は英語とする。日本語側は、英語側と本文が同じ（翻訳していない英語の
        ソースコード、e.g. MIB）なら英語とし、それ以外は None（親の言語を引き継ぐ）を返す。
        """
        if self.lang == 'en':
            return 'en'
        en_text = self.sourcecode_en.get(x.get('pn'))
        if en_text is not None and en_text == (x.text or ''):
            return 'en'
        return None

    def render1_artwork(self, h, x):
        type = x.get('type')
        align = x.get('align', 'left')

        div = build('div', lang='')
        h.append(div)
        # anchor が pn と同じ場合は set_pn_id で div 自身に付く ID と重複するので省略する
        anchor = x.get('anchor')
        if anchor and anchor != x.get('pn'):
            div.append(build('span', id='%s-%s'%(anchor,self.lang)))
        if type == 'svg':
            # Extract and append SVG elements
            for child in x:
                if isinstance(child.tag, str) and 'svg' in child.tag:
                    # Deep copy the SVG element to preserve all attributes and content
                    import copy
                    svg_copy = copy.deepcopy(child)
                    div.append(svg_copy)
        elif type not in ['binary-art']:
            text = x.text + ''.join(c.tail for c in x)
            text = text.expandtabs()
            text = '\n'.join(l.rstrip() for l in text.split('\n'))
            pre = build('pre')
            pre.text = text
            self.set_scrollable_attrs(pre, x, 'Figure', '図')
            div.append(pre)
        return div

    def scrollable_label(self, x, default_en, default_ja):
        """横スクロールする要素の aria-label にする図名（e.g. Figure 1: 見出し）を返す"""
        figure = next(x.iterancestors('figure'), None)
        if figure is None:
            return default_ja if self.lang == 'ja' else default_en
        if figure in self.figure_labels:
            return self.figure_labels[figure]
        pn = figure.get('pn') or ''
        text = pn.replace('-', ' ', 1).title().split(' ', 1)
        if len(text) == 2 and text[0] == 'Figure':
            label = self.section_label(text[0], text[1])
        else:
            label = ' '.join(text) or (default_ja if self.lang == 'ja' else default_en)
        name = figure.find('name')
        if name is not None:
            # aria-label に改行が入らないよう空白をまとめる
            title = ' '.join(clean_text(''.join(name.itertext())).split())
            if title:
                label += ': ' + title
        return label

    def set_scrollable_attrs(self, pre, x, default_en, default_ja):
        """横スクロールする <pre> をキーボードでスクロールできるようにする"""
        pre.set('tabindex', '0')
        pre.set('role', 'region')
        pre.set('aria-label', self.scrollable_label(x, default_en, default_ja))

    def render1_artset(self, h, x):
        # artset contains alternative representations of the same content
        # Prefer SVG if available, otherwise use first non-SVG artwork
        svg_artwork = None
        other_artwork = []
        
        for c in x:
            if isinstance(c.tag, str) and c.tag.endswith('artwork'):
                artwork_type = c.get('type')
                if artwork_type == 'svg':
                    svg_artwork = c
                else:
                    other_artwork.append(c)
        
        # Render SVG if available, otherwise render first alternative
        if svg_artwork is not None:
            self.render1(h, svg_artwork)
        elif other_artwork:
            self.render1(h, other_artwork[0])
        
        return None

    def render1_figure(self, h, x):
        name = x.find('name')
        name_slug = None
        if name != None:
            name_slug = name.get('slugifiedName')

        figure = build('figure')
        h.append(figure)

        # anchor が pn と同じ場合は set_pn_id で figure 自身に付く ID と重複するので省略する
        anchor = x.get('anchor')
        if anchor and anchor != x.get('pn'):
            figure.append(build('span', id='%s-%s'%(anchor,self.lang)))

        # キャプション
        # 中の図やソースコードの aria-label にも使うので、先に組み立てておく
        caption = build('figcaption')
        pn = x.get('pn')
        a1 = build('span')
        # 英語側は従来どおり pn 全体を title() する（e.g. figure-6a → Figure 6A）
        text = pn.replace('-', ' ', 1).title().split(' ', 1)
        # TXT 原本で「Table N:」と番号付けされた図（pn が table-N）は「表N」にする
        if len(text) == 2 and text[0] in ('Figure', 'Table'):
            a1.text = self.section_label(text[0], text[1])
        else:
            a1.text = ' '.join(text)
        caption.append(a1)
        label = a1.text
        if name != None:
            a1.tail = ':\n'
            a2 = build('span')
            caption.append(a2)
            self.inline_text_renderer(a2, name)
            # 参照などのインライン要素の文字列も含め、改行が入らないよう空白をまとめる
            title = ' '.join(''.join(a2.itertext()).split())
            if title:
                label += ': ' + title
        if label:
            self.figure_labels[x] = label

        for c in x:
            self.render1(figure, c)

        figure.append(caption)
        return figure

    # 引用
    def render1_blockquote(self, h, x):
        quote = build('blockquote')
        h.append(quote)
        if x.text:
            quote.text = x.text
        for c in x:
            self.render1(quote, c)
        return quote

    def render1_aside(self, h, x):
        aside = build('aside')
        h.append(aside)
        for c in x:
            self.render1(aside, c)
        return aside

    def render1_references(self, h, x):
        self.part = x.tag
        section = build('section')
        h.append(section)
        # 参考文献セクションの anchor（xref の参照先）
        anchor = x.get('anchor')
        if anchor:
            section.set('id', self.unique_id('%s-%s' % (anchor, self.lang)))
        hh = section
        for c in x:
            if c.tag in ['reference', 'referencegroup'] and hh.tag != 'dl':
                dl = build('dl')
                hh.append(dl)
                dl.set('class', 'references')
                hh = dl
            self.render1(hh, c)
        return section

    # 参考文献のグループ（BCP など）
    def render1_referencegroup(self, h, x):
        dt = build('dt', id='%s-%s'%(x.get('anchor'),self.lang))
        h.append(dt)
        dt.text = '[%s]' % x.get('derivedAnchor')
        dd = build('dd')
        dd.set('class', 'break')
        h.append(dd)
        for c in x:
            if c.tag == 'reference':
                self.render1(dd, c)
        target = x.get('target')
        if target:
            div = build('div')
            dd.append(div)
            a = build('a', href=target)
            a.text = target
            div.text = '<'
            div.append(a)
            a.tail = '>'
        return dt

    # 参考文献
    def render1_reference(self, h, x):
        p = x.getparent()
        if p.tag == 'referencegroup':
            div = build('div', id='%s-%s'%(x.get('anchor'),self.lang))
            h.append(div)
            outer = div
            inner = div
        else:
            dt = build('dt', id='%s-%s'%(x.get('anchor'),self.lang))
            h.append(dt)
            dt.text = '[%s]' % x.get('derivedAnchor')
            dd = build('dd')
            dd.set('class', 'break')
            h.append(dd)
            outer = dt
            inner = dd

        # Deal with parts in the correct order
        for c in x.iterdescendants('author'):
            self.render1(inner, c)
        for ctag in ('title', 'refcontent', 'stream', 'seriesInfo', 'date', ):
            for c in x.iterdescendants(ctag):
                if len(inner):
                    inner[-1].tail = ', '
                self.render1(inner, c)

        if p.tag != 'referencegroup':
            # リンクを追加
            target = x.get('target')
            if target:
                if len(inner):
                    inner[-1].tail = ', '
                a = build('a', href=target)
                a.text = target
                span = build('span')
                span.text = '<'
                span.append(a)
                a.tail = '>'
                inner.append(span)
        for c in x.iterdescendants('annotation'):
            if len(inner) and not inner[-1].tail:
                inner[-1].tail = ', '
            self.render1(inner, c)
        return outer

    def render1_author(self, h, x):
        p = x.getparent()
        if self.part == 'front':
            pass # TODO
        elif self.part == 'back' or p.tag == 'section':
            # このドキュメントの著者（Authors' Addresses）
            card = build('address')
            h.append(card)

            # 氏名
            name, ascii = full_author_name_set(x)
            role = short_author_role(x)
            card.append(wrap_ascii('div', name, ascii, role, classes='author-name'))

            # 所属
            org = full_org_name(x)
            if org:
                org_div = build('div')
                org_div.set('class', 'author-org')
                org_div.text = org
                card.append(org_div)

            # 郵送先住所
            postal = x.find('address/postal')
            if postal is not None:
                for line in postal_lines(postal):
                    line.set('class', 'author-postal')
                    card.append(line)

            # 電話番号・FAX 番号
            for tag, label, cls in (('phone', 'Phone', 'author-phone'), ('facsimile', 'Fax', 'author-fax')):
                for c in x.findall('address/%s' % tag):
                    number = clean_text(''.join(c.itertext())).strip()
                    if not number:
                        continue
                    div = build('div')
                    div.set('class', cls)
                    span = build('span')
                    span.text = '%s:' % label
                    span.tail = ' '
                    div.append(span)
                    scheme = 'tel' if tag == 'phone' else 'fax'
                    # 「(703) 734-9000 or (703) 448-0210」のように複数の番号が
                    # 並ぶ場合は、番号ごとに別のリンクにする
                    parts = re.split(r'(\s+or\s+)', number)
                    if len(parts) > 1 and all(tel_uri(p) for p in parts[::2]):
                        prev = None
                        for i, p in enumerate(parts):
                            if i % 2:
                                prev.tail = p
                                continue
                            prev = build('a', href='%s:%s' % (scheme, tel_uri(p)))
                            prev.text = p
                            div.append(prev)
                    elif tel_uri(number):
                        a = build('a', href='%s:%s' % (scheme, tel_uri(number)))
                        a.text = number
                        div.append(a)
                    else:
                        # 「Use email」のように番号のない説明はリンクにしない
                        span.tail += number
                    card.append(div)

            # メールアドレス（複数可）
            for email in x.findall('.//email'):
                if email.text and email.text.strip():
                    email_div = build('div')
                    email_div.set('class', 'author-email')
                    a = build('a', href='mailto:%s' % email.text.strip())
                    a.text = email.text.strip()
                    email_div.append(a)
                    card.append(email_div)

            # URI
            for c in x.findall('address/uri'):
                uri = clean_text(''.join(c.itertext())).strip()
                if not uri:
                    continue
                uri_div = build('div')
                uri_div.set('class', 'author-uri')
                if re.match(r'^https?://', uri, re.IGNORECASE):
                    a = build('a', href=uri)
                    a.text = uri
                    uri_div.append(a)
                else:
                    uri_div.text = uri
                card.append(uri_div)

            card.tail = x.tail
            return card
        elif self.part == 'references':
            # 参考文献の著者
            prev  = x.getprevious()
            if prev.tag == 'author':
                prev_name = ref_author_name_first(prev)[0]
            else:
                prev = None
                prev_name = ''

            next  = x.getnext()
            if next is not None and next.tag == 'author':
                after_next = next.getnext()
                if after_next is not None and after_next.tag != 'author':
                    after_next = None
            else:
                next = None
                after_next = None

            role = short_author_role(x)

            # I do not know why "prev_name == ''" is a condition only for prev, but keeping behavior
            is_first = (prev is None) or (prev_name == '')
            is_last = next is None
            is_second_to_last = (not is_last) and (after_next is None)

            # Choose name format.
            if is_last and not is_first:
                # This is the last author in a list. Use the "last author" name format.
                name, ascii = ref_author_name_last(x)
            else:
                # All other cases use the "first author" name format.
                name, ascii = ref_author_name_first(x)

            # 氏名がない場合（組織のみなど）は役割だけが表示されないようにする
            span = wrap_ascii('span', name, ascii, role if name else '')
            span.set('class', 'refAuthor')

            # Now determine whether the span should be trailed by a conjunction.
            tail = span.tail or ''
            if not is_last:
                # This is not the last author in the list. A conjunction may be needed.
                if not is_second_to_last:
                    # This is not last and not second-to-last, so insert a comma.
                    tail += ', '
                else:
                    # This is the second-to-last author, so 'and' is needed. May also need a comma.
                    if is_first:
                        # Both first and second-to-last means only two authors. No comma needed.
                        tail += ' and '
                    else:
                        # There must be at least 3 authors, so include a comma.
                        tail += ', and '
            span.tail = tail

            if ''.join(span.itertext()).strip():
                h.append(span)
            return span

    def render1_contact(self, h, x):
        if x.getparent().tag == 'section':
            # セクション直下の連絡先は著者情報と同じ形式で表示する
            return self.render1_author(h, x)
        name, ascii = full_author_name_set(x)
        span = wrap_ascii('span', name, ascii, '', classes='contact-name')
        span.tail = x.tail
        h.append(span)
        return span

    def render1_seriesinfo(self, h, x):
        name = x.get('name')
        value = x.get('value')
        if self.part == 'front':
            pass # TODO
        elif self.part == 'references':
            span = build('span')
            span.text = '%s %s' % (name, value)
            span.set('class', 'seriesInfo')
            h.append(span)
            return span

    def render1_title(self, h, x):
        span = build('span')
        h.append(span)

        pp = x.getparent().getparent()
        title = '\u2028'.join(x.itertext())
        if pp.get("quoteTitle") == 'true':
            title = '"%s"' % title
        ascii = x.get('ascii')

        if self.part == 'references':
            span = wrap_ascii('span', clean_text(title), ascii, '', classes='refTitle')
            h.append(span)
            return span
        else:
            rfc_number = self.root_en.get('number')
            h1 = build('h1', id='rfcnum-%s' % self.lang)
            h1.text = 'RFC %s' % rfc_number
            h.append(h1)
            h1 = build('h1', id='title-%s' % self.lang)
            h1.text = title
            h.append(h1)
            return h1

    def render1_refcontent(self, h, x):
        span = build('span')
        h.append(span)
        span.set('class', 'refContent')
        span.text = x.text
        for c in x:
            self.render(span, c)

    def render1_annotation(self, h, x):
        span = build('span')
        h.append(span)
        span.set('class', 'annotation')
        span.text = x.text
        for c in x:
            self.render1(span, c)
        return span

    def render1_date(self, h, x):
        have_date = x.get('day') or x.get('month') or x.get('year')
        year, month, day = extract_date(x)
        text = format_date(year, month, day)
        datetime = format_date_iso(year, month, day) if have_date else None
        if x.text and have_date:
            text = "%s (%s)" % (x.text, text)
        elif x.text:
            text = x.text
        if datetime:
            time = build('time', datetime=datetime)
            if x.getparent() == self.root_en.find('front'):
                time.set('class', 'published')
            elif list(x.iterancestors('reference')):
                time.set('class', 'refDate')
            time.text = text
            h.append(time)
        elif text:
            time = build('span')
            time.text = text
            h.append(time)
        else:
            time = None
        return time

    @staticmethod
    def split_pn(pn):
        """Split a pn into meaningful parts

        Returns a tuple (element_type, section_number, paragraph_number).
        If there is no paragraph number, it will be None.
        """
        parts = pn.split('-', 2)
        elt_type = parts[0]
        sect_num = parts[1]
        paragraph_num = parts[2] if len(parts) > 2 else None

        # see if section num needs special handling
        components = sect_num.split('.', 1)
        if components[0] in ['appendix', 'boilerplate', 'note', 'toc']:
            sect_num = components[1]  # these always have a second component
        return elt_type, sect_num, paragraph_num

    @staticmethod
    def level_of_section_num(num):
        """Determine hierarchy level of a section number

        Top level items have level 1. N.B., num is a string.
        """
        num_with_no_trailing_dot = num.rstrip('.')
        components = num_with_no_trailing_dot.split('.')
        if any([len(cpt) == 0 for cpt in components]):
            log.warn('Empty section number component in "{}"'.format(num))
        return len(components)

    @classmethod
    def is_top_level_section(cls, num):
        return cls.level_of_section_num(num) == 1

    appendix_pn_re = re.compile(r'^section-[a-z]\.|^section-appendix\.')
    @classmethod
    def is_appendix(cls, pn):
        """Is a section with this number an appendix?"""
        return cls.appendix_pn_re.match(pn) is not None

RFC_INDEX_NS = '{https://www.rfc-editor.org/rfc-index}'

def metadata_from_index(rfc_number, path='src/rfcs/rfc-index.xml'):
    """rfc-index.xml から RFC のメタデータを取り出して dict で返す。

    - pub_date: 発行日。"June 2022" や "1 April 1998" の形式。
      同期 JSON の pub_date は、月末に発行された RFC で翌月にずれていることがある
      （例: RFC 8034 は 2017-02-28 発行だが JSON は "March 2017"）。
      rfc-index.xml の日付は RFC Editor の情報ページと一致するので、こちらを優先する。
    - is_also: その RFC が属する STD・BCP・FYI の番号（例: ["STD66"]）。
      同期 JSON には含まれないので rfc-index.xml から取る。

    見つからない項目は dict に含めない。
    """
    result = {}
    if not os.path.exists(path):
        return result
    doc_id = 'RFC%d' % int(rfc_number)
    for _, entry in lxml.etree.iterparse(path, tag=RFC_INDEX_NS + 'rfc-entry'):
        if entry.findtext(RFC_INDEX_NS + 'doc-id') != doc_id:
            entry.clear()
            continue
        date = entry.find(RFC_INDEX_NS + 'date')
        if date is not None:
            parts = [date.findtext(RFC_INDEX_NS + k) for k in ('day', 'month', 'year')]
            parts = [p.strip() for p in parts if p and p.strip()]
            if parts:
                result['pub_date'] = ' '.join(parts)
        is_also = [d.text.strip() for d in entry.iterfind(RFC_INDEX_NS + 'is-also/' + RFC_INDEX_NS + 'doc-id') if d.text]
        if is_also:
            result['is_also'] = is_also
        break
    return result

def main():
    rfc_number = sys.argv[1]
    parserEN = xml2rfc.XmlRfcParser("src/en/rfc%s.xml" % (rfc_number,))
    rfcEN = parserEN.parse()
    parserJA = xml2rfc.XmlRfcParser("src/ja/rfc%s.xml" % (rfc_number,))
    rfcJA = parserJA.parse()

    # メタデーターを取得
    with open("src/rfcs/rfc%s.json" % (rfc_number,), 'r') as file:
        metadata = json.load(file)
    metadata.update(metadata_from_index(rfc_number))

    writer = HtmlWriter(rfcEN, rfcJA, metadata)
    writer.write(rfc_number)

if __name__ == "__main__":
    main()
