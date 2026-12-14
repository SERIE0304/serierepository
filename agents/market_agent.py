"""
🌏 market_agent.py — マーケットインテル（世界 → 日本 → 那須）データ収集

毎朝 GitHub Actions で実行し、経営ダッシュボードの「マーケットマップ」
(task-app/market.html) が読む task-app/market-data.json を作ります。

APIキー不要の公開データだけを使います:
  - 為替 ............ Frankfurter（欧州中央銀行の参照レート）
  - 天気 ............ Open-Meteo（那須塩原の7日予報）
  - 祝日 ............ holidays-jp（内閣府の祝日データ）
  - ニュース ........ Google ニュース RSS

実行: cd agents && python market_agent.py
"""
import json
import os
import re
import sys
import urllib.parse
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

JST = timezone(timedelta(hours=9))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'task-app', 'market-data.json')
UA = {'User-Agent': 'Mozilla/5.0 (market-intel bot)'}

# 拠点
NASU = (36.9617, 140.0461)        # 那須塩原（SERIE・黒磯）
KUROISO = (36.9731, 140.0555)     # 那須塩原市中央町3-12（SERIE・Honey LaRva 黒磯店）
URA = (36.9731 - 0.004, 140.0555 + 0.004)   # レストラン Ura no kado（SERIEと同じ建物。地図で重ならないよう少しずらす）
OTAWARA = (36.8697, 140.0255)     # Honey LaRva 大田原店（大田原市山の手1-7-7）
TOKYO = (35.6812, 139.7671)

# ── 地名 → 座標（ニュースを地図に置くため） ──
JP_PLACES = [
    ('黒磯', KUROISO), ('那須塩原', NASU), ('塩原', (36.97, 139.82)), ('那須', (37.02, 140.12)),
    ('大田原', OTAWARA), ('矢板', (36.81, 139.92)), ('さくら市', (36.69, 139.97)),
    ('日光', (36.72, 139.70)), ('鬼怒川', (36.83, 139.72)), ('宇都宮', (36.555, 139.883)),
    ('鹿沼', (36.57, 139.74)), ('真岡', (36.44, 140.01)), ('益子', (36.47, 140.10)),
    ('小山', (36.31, 139.80)), ('栃木市', (36.38, 139.73)), ('佐野', (36.31, 139.58)),
    ('足利', (36.34, 139.45)), ('白河', (37.13, 140.21)), ('郡山', (37.40, 140.36)),
    ('福島', (37.75, 140.47)), ('水戸', (36.37, 140.47)), ('茨城', (36.34, 140.45)),
    ('群馬', (36.39, 139.06)), ('高崎', (36.32, 139.00)), ('前橋', (36.39, 139.06)),
    ('さいたま', (35.86, 139.65)), ('埼玉', (35.86, 139.65)), ('横浜', (35.44, 139.64)),
    ('千葉', (35.61, 140.12)), ('渋谷', (35.66, 139.70)), ('新宿', (35.69, 139.70)),
    ('東京', TOKYO), ('仙台', (38.27, 140.87)), ('大阪', (34.69, 135.50)),
    ('京都', (35.01, 135.77)), ('名古屋', (35.18, 136.91)), ('福岡', (33.59, 130.40)),
    ('札幌', (43.06, 141.35)), ('北海道', (43.06, 141.35)), ('沖縄', (26.21, 127.68)),
    ('栃木', (36.555, 139.883)),
]
WORLD_PLACES = [
    (r'\b(U\.?S\.?|USA|America|American|Las Vegas|New York|California)\b|アメリカ|米国', 'us', (39.0, -98.0)),
    (r'\b(UK|Britain|British|England|London)\b|イギリス|英国', 'gb', (53.0, -1.5)),
    (r'\b(Australia|Australian|Sydney|Melbourne)\b|オーストラリア|豪州', 'au', (-25.0, 134.0)),
    (r'\b(Korea|Korean|Seoul)\b|韓国', 'kr', (36.5, 127.8)),
    (r'\b(China|Chinese|Beijing|Shanghai)\b|中国', 'cn', (35.0, 104.0)),
    (r'\b(Taiwan|Taipei)\b|台湾', 'tw', (23.7, 121.0)),
    (r'\b(Hong Kong)\b|香港', 'hk', (22.3, 114.2)),
    (r'\b(Thailand|Thai|Bangkok)\b|タイ(?!トル|ム|プ|ヤ|ミング)', 'th', (15.0, 101.0)),
    (r'\b(Singapore)\b|シンガポール', 'sg', (1.35, 103.8)),
    (r'\b(Philippines|Filipino|Manila)\b|フィリピン', 'ph', (12.9, 121.8)),
    (r'\b(Vietnam)\b|ベトナム', 'vn', (14.1, 108.3)),
    (r'\b(France|French|Paris)\b|フランス', 'fr', (46.6, 2.4)),
    (r'\b(Germany|German|Berlin)\b|ドイツ', 'de', (51.2, 10.4)),
    (r'\b(Canada|Canadian)\b|カナダ', 'ca', (56.1, -106.3)),
    (r'\b(Mexico|Mexican)\b|メキシコ', 'mx', (23.6, -102.5)),
    (r'\b(Saudi|Riyadh)\b|サウジ', 'sa', (23.9, 45.1)),
    (r'\b(Japan|Japanese|Tokyo)\b', 'jp', TOKYO),
]

# 為替（ECB参照レートで取れる通貨のみ。台湾ドルは対象外）
FX = [
    ('USD', 'us', 'アメリカ', (39.0, -98.0)),
    ('EUR', 'eu', 'ユーロ圏', (50.0, 10.0)),
    ('GBP', 'gb', 'イギリス', (53.0, -1.5)),
    ('AUD', 'au', 'オーストラリア', (-25.0, 134.0)),
    ('KRW', 'kr', '韓国', (36.5, 127.8)),
    ('HKD', 'hk', '香港', (22.3, 114.2)),
    ('CNY', 'cn', '中国', (35.0, 104.0)),
    ('SGD', 'sg', 'シンガポール', (1.35, 103.8)),
    ('THB', 'th', 'タイ', (15.0, 101.0)),
]

NEWS_QUERIES = {
    'serie': [
        ('ja', '那須 観光 OR 那須塩原 観光 OR 黒磯 OR 塩原温泉'),
        ('ja', '訪日外国人 栃木 OR インバウンド 那須 OR インバウンド 日光'),
        ('ja', '訪日客 過去最高 OR 訪日外国人 旅行 海外'),
    ],
    'larva': [
        ('ja', 'ボクシング フィットネス ジム'),
        ('ja', '大田原 健康 OR 那須塩原 健康 OR 栃木 フィットネス'),
        ('ja', 'ボクシング 世界戦 OR 海外 フィットネス トレンド'),
    ],
    'panda': [
        ('ja', 'キッチンカー 出店募集 栃木 OR マルシェ 出店者募集 栃木'),
        ('ja', '那須塩原 イベント OR 大田原 イベント OR 宇都宮 イベント'),
        ('ja', 'キッチンカー 出店募集 東京 OR マルシェ 出店者募集 東京'),
    ],
    'ura': [
        ('ja', '那須塩原 グルメ OR 黒磯 カフェ OR 黒磯 レストラン OR 那須 ランチ'),
        ('ja', '黒磯 イベント OR 那須塩原 イベント OR 那須 イベント'),
        ('ja', '外食 トレンド OR 飲食店 トレンド OR 外食産業'),
    ],
}

# 食材の値動き（ニュースの見出しから「高騰」「値下がり」を数える）
FOOD_QUERIES = [
    '野菜 価格 高騰 OR 野菜 値下がり', 'コメ 価格 OR 米 価格', '卵 価格 OR 鶏卵 相場',
    '牛肉 価格 OR 豚肉 価格 OR 鶏肉 価格', '鮮魚 価格 OR 魚 高騰 OR 水産物 価格', '食材 値上げ OR 食品 値上げ',
]
FOOD_ITEMS = [
    ('野菜', r'野菜|キャベツ|白菜|レタス|トマト|玉ねぎ|タマネギ|大根|にんじん|ニンジン|じゃがいも|ジャガイモ|ねぎ|ネギ|きゅうり|ブロッコリー'),
    ('米', r'(?<!欧)(?<!日)米(?!国|軍|政|大統領|株|中|紙)|コメ|新米'),
    ('卵', r'卵|鶏卵|たまご'),
    ('牛肉', r'牛肉|和牛'), ('豚肉', r'豚肉'), ('鶏肉', r'鶏肉|鶏もも|鶏むね|鶏モモ|鶏ムネ'),
    ('魚介', r'鮮魚|魚|鮭|サケ|サンマ|ブリ|サバ|マグロ|カキ|ホタテ|エビ|カニ|水産'),
    ('小麦・油', r'小麦|パスタ|食用油|油脂'),
    ('乳製品', r'牛乳|バター|チーズ|乳製品'),
    ('調味料', r'醤油|しょうゆ|味噌|みそ|砂糖|調味料'),
]
FOOD_UP = r'高騰|値上げ|値上がり|高値|上昇|最高値|品薄|不作|高止まり'
FOOD_DOWN = r'値下げ|値下がり|下落|安値|安く|豊作|落ち着|価格低下|割安'

# 月ごとの定番シーズン（各事業の打ち手）
SEASON = {
    'serie': {
        1: ('冬休み・スキー', 'ハンターマウンテン・マウントジーンズ等のスキー客。連泊プランを前面に'),
        2: ('スキー・春節', '春節（中華圏の旧正月）で台湾・香港・中国の予約が増える時期。英語/中国語の案内を整備'),
        3: ('春休み・卒業旅行', '学生グループ向けの人数割を用意'),
        4: ('桜・新年度', '黒磯・那須の桜。週末は料金を強めに'),
        5: ('GW', 'GWは最高値の期間。最低2泊を設定'),
        6: ('閑散期', '平日の長期滞在・ワーケーション割で稼働を埋める'),
        7: ('避暑シーズン', '高原の避暑需要。家族向け・ペット可の訴求'),
        8: ('お盆・避暑ピーク', '年間ピーク。料金は強気に、直前割は不要'),
        9: ('シルバーウィーク', '連休の並び次第で単価アップ'),
        10: ('紅葉', '那須・塩原の紅葉。週末は満室狙いで早めに料金を上げる'),
        11: ('紅葉後半', '平日は需要が落ちるので平日割で調整'),
        12: ('年末年始', '年末年始は最高値。12月前半は閑散なので早割を'),
    },
    'larva': {
        1: ('新年の目標', '1年でいちばん入会が多い月。体験無料キャンペーンを集中投下'),
        2: ('継続フォロー', '1月入会者が辞めやすい時期。声かけ・成果測定を'),
        3: ('新生活準備', '転勤・進学の入れ替え。退会防止と新規の両にらみ'),
        4: ('新生活', '新社会人・学生向けの学割/新生活割'),
        5: ('夏前ダイエット', '「夏までに」訴求が最も効く時期'),
        6: ('夏前ダイエット', 'ビフォーアフター投稿でSNS集客'),
        7: ('夏休み', 'キッズボクシング・親子体験の好機'),
        8: ('夏休み', '学生の短期集中コース'),
        9: ('運動の秋', '健康診断の結果が出る時期。法人・健康経営向け提案'),
        10: ('スポーツの秋', '自治体の健康イベント・スポーツフェスに出展'),
        11: ('忘年会前', '「年末までに−3kg」企画'),
        12: ('年末', '1月の入会ピークに向けて年内に告知と予約受付を開始'),
    },
    'panda': {
        1: ('初詣・新春', '初詣・新春市の出店。温かいカステラ訴求'),
        2: ('冬のイベント', '雪まつり・冬花火系イベント'),
        3: ('春のイベント準備', '4〜5月のマルシェ出店申込の締切が集中'),
        4: ('お花見・春マルシェ', '週末マルシェのピーク開始'),
        5: ('GW', '大型イベントが集中。連日出店で売上の山を作る'),
        6: ('梅雨', '屋内・屋根付き会場を優先'),
        7: ('夏祭り', '夏祭り・花火大会の出店募集は5〜6月締切が多い'),
        8: ('夏祭りピーク', '夜祭り向けに光る看板・SNS告知'),
        9: ('秋のイベント', '秋祭り・収穫祭'),
        10: ('秋祭りピーク', 'ハロウィン・収穫祭。キャラ商品が強い時期'),
        11: ('秋マルシェ', 'クリスマスマーケットの出店申込'),
        12: ('クリスマス・年末', 'クリスマスマーケット・年末イベント'),
    },
    'ura': {
        1: ('新年会', '新年会の団体予約。少人数の「新年会プラン」を用意'),
        2: ('閑散期', '平日限定メニュー・バレンタインのデザートで来店理由を作る'),
        3: ('歓送迎会', '歓送迎会の予約受付。幹事向けの案内をSNS・店頭に'),
        4: ('歓迎会・お花見', '歓迎会とお花見のテイクアウト'),
        5: ('GW観光', 'GWは観光客が増える。SERIE宿泊客にも案内'),
        6: ('梅雨の閑散期', '雨の日割・平日ランチ強化'),
        7: ('夏休み観光', '家族連れ・観光客向けのメニュー表示（英語メニューも）'),
        8: ('お盆・帰省', '帰省客の集まり・家族会の予約'),
        9: ('秋の行楽', '旬の食材（新米・きのこ）フェア'),
        10: ('紅葉観光', '紅葉の観光客。週末ランチの回転を上げる'),
        11: ('忘年会予約', '忘年会の予約受付をスタート。早割で枠を埋める'),
        12: ('忘年会・クリスマス', '忘年会・クリスマスのコース。年末年始の営業日を告知'),
    },
}


def fetch(url, timeout=20, accept=None, tries=3):
    import time
    req = urllib.request.Request(url, headers={**UA, **({'Accept': accept} if accept else {})})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.read()
        except urllib.error.HTTPError as e:   # 混雑（429/503）は少し待って再試行
            if e.code not in (429, 500, 502, 503) or i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


def fetch_json(url):
    return json.loads(fetch(url, accept='application/json').decode('utf-8'))


def ymd(d):
    return d.strftime('%Y-%m-%d')


def md(d):
    return f'{d.month}/{d.day}'


WD = '月火水木金土日'


# ── 為替 ──
def get_fx(today):
    start = today - timedelta(days=35)
    codes = ','.join(c for c, *_ in FX)
    data = fetch_json(f'https://api.frankfurter.app/{ymd(start)}..?from=JPY&to={codes}')
    rates = data['rates']
    days = sorted(rates)
    last = days[-1]
    target = ymd(today - timedelta(days=30))
    base = next((d for d in days if d >= target), days[0])
    out = []
    for code, flag, name, pos in FX:
        now, then = rates[last].get(code), rates[base].get(code)
        if not now or not then:
            continue
        jpy, jpy0 = 1 / now, 1 / then
        out.append({
            'code': code, 'flag': flag, 'name': name, 'lat': pos[0], 'lng': pos[1],
            'jpy': round(jpy, 4 if jpy < 1 else 2), 'chg30': round((jpy - jpy0) / jpy0 * 100, 2),
            'asOf': last,
        })
    return out


# ── 天気（那須塩原） ──
WMO = {0: '快晴', 1: '晴れ', 2: '晴れ時々曇', 3: '曇り', 45: '霧', 48: '霧', 51: '霧雨', 53: '霧雨', 55: '霧雨',
       56: '着氷性の霧雨', 57: '着氷性の霧雨', 61: '小雨', 63: '雨', 65: '大雨', 66: '着氷性の雨', 67: '着氷性の雨',
       71: '小雪', 73: '雪', 75: '大雪', 77: '雪', 80: 'にわか雨', 81: 'にわか雨', 82: '激しいにわか雨',
       85: 'にわか雪', 86: '強いにわか雪', 95: '雷雨', 96: '雷雨', 99: '雷雨'}


def get_weather():
    q = urllib.parse.urlencode({
        'latitude': NASU[0], 'longitude': NASU[1], 'timezone': 'Asia/Tokyo', 'forecast_days': 7,
        'daily': 'weathercode,temperature_2m_max,temperature_2m_min,precipitation_probability_max,snowfall_sum',
    })
    d = fetch_json(f'https://api.open-meteo.com/v1/forecast?{q}')['daily']
    out = []
    for i, day in enumerate(d['time']):
        code = d['weathercode'][i]
        pop = d['precipitation_probability_max'][i] or 0
        out.append({
            'date': day, 'code': code, 'label': WMO.get(code, '—'),
            'tmax': d['temperature_2m_max'][i], 'tmin': d['temperature_2m_min'][i],
            'pop': pop, 'snow': d['snowfall_sum'][i] or 0,
            'outdoor': '◎' if pop < 30 and code <= 3 else ('△' if pop < 60 and code < 65 else '×'),
        })
    return out


# ── 祝日・連休 ──
def get_holidays(today):
    raw = fetch_json('https://holidays-jp.github.io/api/v1/date.json')
    hol = {k: v for k, v in raw.items() if k >= ymd(today)}

    def off(d):
        if d.weekday() >= 5 or ymd(d) in hol:
            return True
        return (d.month == 12 and d.day >= 29) or (d.month == 1 and d.day <= 3)  # 年末年始

    runs, d, end = [], today, today + timedelta(days=75)
    while d <= end:
        if off(d):
            s = d
            while off(d + timedelta(days=1)):
                d += timedelta(days=1)
            n = (d - s).days + 1
            if n >= 3:
                names = sorted({hol[ymd(s + timedelta(days=i))] for i in range(n) if ymd(s + timedelta(days=i)) in hol})
                runs.append({'start': ymd(s), 'end': ymd(d), 'days': n, 'names': names})
        d += timedelta(days=1)
    upcoming = [{'date': k, 'name': v} for k, v in sorted(hol.items())][:8]
    return upcoming, runs


# ── ニュース ──
def geotag(text):
    for name, pos in JP_PLACES:
        if name in text:
            return {'scope': 'japan' if name in ('東京', '大阪', '京都', '名古屋', '福岡', '札幌', '北海道', '沖縄', '仙台',
                                                 '横浜', '千葉', 'さいたま', '埼玉', '渋谷', '新宿') else 'local',
                    'place': name, 'lat': pos[0], 'lng': pos[1]}
    for pat, flag, pos in WORLD_PLACES:
        if re.search(pat, text):
            return {'scope': 'japan' if flag == 'jp' else 'world', 'place': flag, 'flag': flag, 'lat': pos[0], 'lng': pos[1]}
    return None


def get_news(lang, query, limit=6):
    hl = {'ja': 'hl=ja&gl=JP&ceid=JP:ja', 'en': 'hl=en-US&gl=US&ceid=US:en'}[lang]
    url = f'https://news.google.com/rss/search?q={urllib.parse.quote(query + " when:14d")}&{hl}'
    root = ET.fromstring(fetch(url))
    items = []
    for it in root.iter('item'):
        title = (it.findtext('title') or '').strip()
        src = (it.findtext('source') or '').strip()
        if src and title.endswith(' - ' + src):
            title = title[: -len(src) - 3]
        try:
            pub = parsedate_to_datetime(it.findtext('pubDate')).astimezone(JST)
        except Exception:
            pub = None
        items.append({'title': title, 'url': it.findtext('link') or '', 'source': src,
                      'date': pub.strftime('%Y-%m-%d') if pub else '', 'lang': lang})
        if len(items) >= limit:
            break
    return items


# ── パンダ 営業候補地（panda_local_research.py の出力）──
VENUE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'panda_sales_candidates.txt')
GEO_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'panda_venue_geo.json')
# 住所が書かれていない候補地の、地図に置く場所（名前の一部 → 国土地理院で引く住所）
VENUE_HINTS = [
    ('明治の森', '那須塩原市青木'), ('アグリパル', '那須塩原市関谷'), ('湯の香しおばら', '那須塩原市関谷'),
    ('友愛の森', '那須町高久乙'), ('那須町観光', '那須町寺子'), ('大田原市産業文化祭', '大田原市本町'),
    ('しらかわマルシェ', '白河市郭内'), ('白河駅', '白河市郭内'), ('白河市キッチンカー', '白河市本町'),
    ('マイタウン白河', '白河市本町'),
]
AREA_FALLBACK = {'那須塩原市': '那須塩原市共墾社', '大田原市': '大田原市本町', '那須町': '那須町寺子', '福島県白河市': '白河市本町'}


def parse_venues(path=VENUE_FILE):
    if not os.path.exists(path):
        return [], None, ''
    text = open(path, encoding='utf-8').read()
    m = re.search(r'生成日時[:：]\s*([\d/]+)', text)
    generated = m.group(1).replace('/', '-') if m else ''
    top_part = text.split('今週すぐ電話すべき', 1)
    body, top = top_part[0], (top_part[1] if len(top_part) > 1 else '')
    venues, area, cur, field = [], '', None, None
    for raw in body.splitlines():
        line = raw.rstrip()
        if line.startswith('▼'):
            area = line[1:].strip()
            continue
        mm = re.match(r'^(★+)\s+(.+)$', line)
        if mm and not line.startswith('★ '):
            cur = {'name': mm.group(2).strip(), 'stars': len(mm.group(1)), 'area': area, 'address': '', 'feature': '',
                   'contact': '', 'tel': '', 'url': '', 'form': '', 'note': ''}
            venues.append(cur)
            field = None
            continue
        if not cur or not line.strip() or line.startswith('━'):
            continue
        fm = re.match(r'^\s*(住所|特徴|問合|形態|備考|営業)[:：]\s*(.*)$', line)
        key = {'住所': 'address', '特徴': 'feature', '問合': 'contact', '形態': 'form', '備考': 'note', '営業': 'hours'}
        if fm:
            field = key[fm.group(1)]
            cur[field] = fm.group(2).strip()
        elif field:
            cur[field] = (cur.get(field, '') + ' ' + line.strip()).strip()
    for v in venues:
        t = re.search(r'TEL[:：]?\s*([\d-]{10,13})', v['contact'])
        v['tel'] = t.group(1) if t else ''
        u = re.search(r'https?://[^\s）)]+', v['contact'] + ' ' + v['note'])
        v['url'] = u.group(0) if u else ''
        v['contact'] = re.sub(r'(TEL[:：]?\s*[\d-]+|公式サイト[:：]?|https?://\S+|[^\s]*ページ[:：]|イベントカレンダー[:：]|\(代表\)|（代表）)', ' ', v['contact'])
        v['contact'] = re.sub(r'\s+', ' ', v['contact']).strip()
    top_name = ''
    tm = re.search(r'→\s*(.+?)（', top)
    if tm:
        top_name = tm.group(1).strip()
    return venues, top_name, generated


def geocode(q, cache):
    if q in cache:
        return cache[q]
    url = 'https://msearch.gsi.go.jp/address-search/AddressSearch?q=' + urllib.parse.quote(q)
    res = fetch_json(url)
    pos = None
    for r in res:
        title = r['properties'].get('title', '')
        if any(k in title for k in ('栃木県', '福島県')):
            lng, lat = r['geometry']['coordinates']
            pos = [round(lat, 5), round(lng, 5)]
            break
    cache[q] = pos
    return pos


def get_venues():
    venues, top_name, generated = parse_venues()
    cache = {}
    if os.path.exists(GEO_CACHE):
        try:
            cache = json.load(open(GEO_CACHE, encoding='utf-8'))
        except Exception:
            cache = {}
    used = {}
    for v in venues:
        q = next((h for k, h in VENUE_HINTS if k in v['name']), None)
        if not q and re.search(r'\d', v['address']):
            q = re.sub(r'（.*?）|\(.*?\)', '', v['address']).strip()
        q = q or AREA_FALLBACK.get(v['area'], v['area'])
        pos = geocode(q, cache)
        if not pos:
            continue
        n = used.get(q, 0)
        used[q] = n + 1
        v['lat'], v['lng'] = pos[0] + 0.012 * n, pos[1] + 0.016 * n   # 同じ場所に重なる時は少しずらす
        v['top'] = bool(top_name) and (top_name.replace('「', '').replace('」', '')[:6] in v['name'].replace('「', '').replace('」', ''))
    with open(GEO_CACHE, 'w', encoding='utf-8') as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)
    return [v for v in venues if 'lat' in v], generated


# ── 競合ジム chocoZAP（公式サイトの店舗検索データ）──
CHOCOZAP_API = 'https://api.public.chococore.chocozap.jp/v1/studios?prefecture_id={pref}&page={page}&per_page=100'
CHOCOZAP_PREFS = (9, 7)          # 栃木県・福島県
CHOCOZAP_RADIUS_KM = 45          # 那須塩原からこの距離以内を地図に出す
LARVA_STORES = (('大田原', OTAWARA), ('黒磯', KUROISO))
LARVA_APPROX = False            # 店舗の住所から位置を取得済み


def km(a, b):
    import math
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def get_chocozap(today):
    stores, total_tochigi = [], 0
    for pref in CHOCOZAP_PREFS:
        page = 1
        while True:
            d = fetch_json(CHOCOZAP_API.format(pref=pref, page=page))
            for st in d.get('studios', []):
                pr = st.get('studio_profile') or {}
                op = st.get('studio_operation') or {}
                if pr.get('latitude') is None:
                    continue
                if pref == 9:
                    total_tochigi += 1
                pos = (pr['latitude'], pr['longitude'])
                if km(pos, NASU) > CHOCOZAP_RADIUS_KM:
                    continue
                near = min(((n, km(pos, p)) for n, p in LARVA_STORES), key=lambda x: x[1])
                opening = (op.get('grand_opening_at') or '')[:10]
                stores.append({
                    'name': pr.get('name', ''), 'address': pr.get('address', ''), 'access': pr.get('access', ''),
                    'lat': round(pos[0], 5), 'lng': round(pos[1], 5), 'opening': opening,
                    'upcoming': bool(opening) and opening > ymd(today),
                    'alwaysOpen': bool(op.get('always_open')),
                    'nearLarva': near[0], 'distKm': round(near[1], 1),
                })
            pg = d.get('pagination') or {}
            if page * pg.get('per_page', 100) >= pg.get('total_count', 0):
                break
            page += 1
    stores.sort(key=lambda x: x['distKm'])
    return {'stores': stores, 'totalTochigi': total_tochigi, 'radiusKm': CHOCOZAP_RADIUS_KM}


def get_food_prices():
    items = []
    for q in FOOD_QUERIES:
        try:
            items += get_news('ja', q, limit=12)
        except Exception as e:
            print(f'  ✗ 食材ニュース {q}: {e}', file=sys.stderr)
    seen, uniq = set(), []
    for n in items:
        if n['title'] not in seen:
            seen.add(n['title'])
            uniq.append(n)
    out = []
    for name, pat in FOOD_ITEMS:
        # 見出しを句読点で区切り、その食材と「高騰／値下がり」が同じ区切りに出たものだけ数える
        def segs(t):
            return [x for x in re.split(r'[、。，,!！?？…「」『』【】()（）\s／/|]+', t) if re.search(pat, x)]
        hits = [n for n in uniq if segs(n['title'])]
        up = [n for n in hits if any(re.search(FOOD_UP, x) for x in segs(n['title']))]
        down = [n for n in hits if any(re.search(FOOD_DOWN, x) for x in segs(n['title'])) and n not in up]
        if not up and not down:
            continue
        trend = 'up' if len(up) > len(down) else 'down' if len(down) > len(up) else 'mixed'
        top = sorted(up if trend == 'up' else down if trend == 'down' else hits, key=lambda x: x['date'], reverse=True)[:3]
        out.append({'item': name, 'trend': trend, 'up': len(up), 'down': len(down), 'headlines': top})
    out.sort(key=lambda x: -(x['up'] + x['down']))
    return {'items': out, 'news': sorted(uniq, key=lambda x: x['date'], reverse=True)[:15]}


# ── シグナル生成 ──
def build_signals(today, fx, weather, holidays, runs, news, venues=(), rivals=None, food=None):
    S = []

    def add(**kw):
        kw.setdefault('priority', 5)
        kw['id'] = f"s{len(S) + 1}"
        S.append(kw)

    # 為替 → SERIE（インバウンド）
    for f in fx:
        c = f['chg30']
        tone = 'up' if c >= 1 else ('down' if c <= -1 else 'info')
        unit = '100' if f['code'] in ('KRW',) else '1'
        val = f['jpy'] * (100 if unit == '100' else 1)
        head = '円安' if c >= 1 else ('円高' if c <= -1 else '横ばい')
        add(biz='serie', scope='world', lat=f['lat'], lng=f['lng'], flag=f['flag'], place=f['name'],
            kind='fx', tone=tone, label=f"{f['name']} {unit}{f['code']}",
            value=f"¥{val:,.2f}  {head} {c:+.1f}%",
            detail=f"30日前比 {c:+.1f}%（{f['asOf']} 時点）。円安ほど{f['name']}からの旅行者にとって日本が割安になります。",
            action=('海外OTA向け料金を上げ気味に。英語ページの露出を強化' if tone == 'up'
                    else '割安感が弱まるので、早割・連泊割で価格の魅力を補う' if tone == 'down'
                    else '大きな変化なし。通常どおり'),
            priority=(9 if f['code'] == 'USD' else 7 if abs(c) >= 2 else 3))

    # 連休 → SERIE 料金 / パンダ 出店
    if runs:
        r = runs[0]
        s, e = date.fromisoformat(r['start']), date.fromisoformat(r['end'])
        name = '・'.join(r['names']) or '連休'
        until = (s - today).days
        add(biz='serie', scope='japan', lat=TOKYO[0], lng=TOKYO[1], flag='jp', place='日本',
            kind='holiday', tone='warn', label=f'次の連休まで{until}日',
            value=f"{md(s)}〜{md(e)}  {r['days']}連休",
            detail=f"{name}。首都圏からの国内客が動く期間です。",
            action='連休中は料金を+20〜30%、最低2泊に。直前割は出さない', priority=9)
        add(biz='panda', scope='japan', lat=TOKYO[0] - 0.25, lng=TOKYO[1] + 0.35, flag='jp', place='首都圏',
            kind='holiday', tone='warn', label='連休イベント',
            value=f"{md(s)}〜{md(e)} 出店チャンス",
            detail=f"{r['days']}連休。各地でイベント・マルシェが増える期間です。",
            action='連休中のイベント出店枠を今週中に確認・申込', priority=6)

    # 天気 → パンダ（屋外販売）/ SERIE（雪）
    wk = [w for w in weather if date.fromisoformat(w['date']).weekday() >= 5]
    if wk:
        txt = ' '.join(f"{WD[date.fromisoformat(w['date']).weekday()]}{w['outdoor']}" for w in wk)
        best = min(wk, key=lambda w: w['pop'])
        good = any(w['outdoor'] == '◎' for w in wk)
        add(biz='panda', scope='local', lat=NASU[0] - 0.05, lng=NASU[1] - 0.13, flag='jp', place='那須塩原',
            kind='weather', tone='up' if good else 'warn', label='今週末の出店天気',
            value=f"{txt}",
            detail=' / '.join(f"{md(date.fromisoformat(w['date']))} {w['label']} 降水{w['pop']}% {w['tmax']:.0f}℃" for w in wk),
            action=(f"{md(date.fromisoformat(best['date']))}({WD[date.fromisoformat(best['date']).weekday()]})の屋外出店を優先"
                    if good else '屋根付き・屋内会場を優先。雨天中止の連絡先を確認'), priority=8)
    snow = sum(w['snow'] for w in weather)
    cold = min(w['tmin'] for w in weather)
    if snow >= 1:
        add(biz='serie', scope='local', lat=KUROISO[0] + 0.06, lng=KUROISO[1] + 0.05, flag='jp', place='那須',
            kind='weather', tone='info', label='降雪予報（7日間）', value=f"積雪 計{snow:.0f}cm",
            detail='那須・塩原エリアに雪の予報。スキー客と、雪道を避けたいキャンセルの両方が起きます。',
            action='スキー場アクセス・スタッドレス案内を予約者に送る', priority=7)
    elif cold <= -3:
        add(biz='panda', scope='local', lat=NASU[0] + 0.1, lng=NASU[1] - 0.2, flag='jp', place='那須塩原',
            kind='weather', tone='info', label='冷え込み', value=f"最低 {cold:.0f}℃",
            detail='朝晩の冷え込みが強い週。', action='「焼きたて・あったか」を看板とSNSで強調', priority=4)

    # 季節の打ち手
    m = today.month
    for biz, pos, place in (('serie', KUROISO, '黒磯'), ('larva', OTAWARA, '大田原'), ('panda', NASU, '那須塩原'), ('ura', URA, '黒磯')):
        t, a = SEASON[biz][m]
        add(biz=biz, scope='local', lat=pos[0], lng=pos[1], flag='jp', place=place, kind='season', tone='info',
            label=f'{m}月のシーズン', value=t, detail=a, action=a, priority=6 if biz == 'larva' else 4)
    nm = m % 12 + 1
    t, a = SEASON['larva'][nm]
    add(biz='larva', scope='local', lat=OTAWARA[0] - 0.06, lng=OTAWARA[1] + 0.12, flag='jp', place='大田原',
        kind='season', tone='warn', label=f'来月（{nm}月）に備える', value=t, detail=a,
        action=f'{nm}月の「{t}」に向けて今月中に告知を開始', priority=8)

    t, a = SEASON['ura'][nm]
    add(biz='ura', scope='local', lat=URA[0] - 0.035, lng=URA[1] + 0.09, flag='jp', place='黒磯',
        kind='season', tone='warn', label=f'来月（{nm}月）に備える', value=t, detail=a,
        action=f'{nm}月の「{t}」に向けて今月中に案内を開始', priority=7)

    # Ura no kado 食材の値動き
    if food and food.get('items'):
        ups = [f['item'] for f in food['items'] if f['trend'] == 'up']
        downs = [f['item'] for f in food['items'] if f['trend'] == 'down']
        val = '　'.join(x for x in ((f"▲高騰 {'・'.join(ups[:4])}" if ups else ''), (f"▼値下がり {'・'.join(downs[:3])}" if downs else '')) if x)
        add(biz='ura', scope='japan', lat=35.6455, lng=139.7850, flag='jp', place='豊洲・全国', kind='food',
            tone='warn' if ups else 'info', label='食材の値動き（直近14日のニュース）', value=val or '目立った値動きなし',
            detail=' / '.join(f"{f['item']}：{f['headlines'][0]['title']}" for f in food['items'][:3]),
            action=(f"{'・'.join(ups[:3])}を多く使うメニューの価格・量を見直し" + (f"、{'・'.join(downs[:2])}でおすすめメニューを" if downs else '')
                    if ups else f"{'・'.join(downs[:2])}が値下がり。おすすめメニューに使う" if downs else ''),
            priority=8 if ups else 5)

    # パンダ 営業候補地
    for v in venues:
        add(biz='panda', scope='local', lat=v['lat'], lng=v['lng'], flag='jp', place=v['area'], kind='venue',
            tone='warn' if v.get('top') else 'info', stars=v['stars'],
            label=('今週の電話先 ' if v.get('top') else '営業候補地 ') + '★' * v['stars'],
            value=v['name'],
            detail=' '.join(x for x in (v['feature'], v['form'] and f"形態：{v['form']}") if x),
            action=(f"{v['name']}に電話（{v['tel']}）して出店の担当者と申込方法を確認" if v.get('top') and v['tel']
                    else f"{v['name']}に出店相談" if v.get('top') else ''),
            tel=v['tel'], url=v['url'], priority=8 if v.get('top') else 1)

    # 競合ジム chocoZAP
    if rivals and rivals.get('stores'):
        for r in rivals['stores']:
            soon = r['upcoming'] or (r['opening'] and (today - date.fromisoformat(r['opening'])).days <= 45)
            add(biz='larva', scope='local', lat=r['lat'], lng=r['lng'], flag='jp', place=r['address'], kind='rival',
                tone='warn' if soon else 'info',
                label=('chocoZAP 新規オープン' if r['upcoming'] else 'chocoZAP 最近オープン' if soon else '競合 chocoZAP'),
                value=f"{r['name']}" + (f"（{md(date.fromisoformat(r['opening']))} 開店）" if soon else ''),
                detail=f"{r['address']}　LaRva {r['nearLarva']}店から約{r['distKm']}km{'（LaRvaの位置は仮）' if LARVA_APPROX else ''}。{r['access']}",
                action=(f"chocoZAP {r['name']}の開店に合わせ、LaRva{r['nearLarva']}店の体験会・紹介キャンペーンを告知"
                        if soon and r['distKm'] <= 15 else ''),
                priority=8 if soon and r['distKm'] <= 15 else 3 if r['distKm'] <= 5 else 1)
        close = [r for r in rivals['stores'] if r['distKm'] <= 10]
        add(biz='larva', scope='local', lat=OTAWARA[0] + 0.05, lng=OTAWARA[1] - 0.16, flag='jp', place='大田原・那須塩原',
            kind='rival', tone='info', label='競合 chocoZAP（LaRvaから10km以内）',
            value=f"{len(close)}店　栃木県内 計{rivals['totalTochigi']}店",
            detail='24時間・低価格のコンビニジム。' + '、'.join(f"{r['name']}（{r['nearLarva']}店から{r['distKm']}km）" for r in close[:6]),
            action='「トレーナーが教える」「ボクシングで楽しく続く」をchocoZAPとの違いとして打ち出す',
            priority=7)

    # ニュース → 位置が分かるものは地図に
    seen = set()
    for biz, items in news.items():
        for n in items:
            g = geotag(n['title'])
            key = n['title'][:30]
            if not g or key in seen:
                continue
            seen.add(key)
            add(biz=biz, scope=g['scope'], lat=g['lat'], lng=g['lng'], flag=g.get('flag', 'jp'), place=g['place'],
                kind='news', tone='info', label=f"ニュース・{n['source'] or g['place']}", value=n['title'],
                detail=f"{n['date']} {n['source']}", url=n['url'], priority=2)
    return S


def main():
    today = datetime.now(JST).date()
    print(f'🌏 マーケットインテル収集中… {today}')
    errors = []

    def safe(name, fn, default):
        try:
            v = fn()
            print(f'  ✓ {name}')
            return v
        except Exception as e:  # 1つ失敗しても他は出す
            print(f'  ✗ {name}: {e}', file=sys.stderr)
            errors.append(f'{name}: {e}')
            return default

    fx = safe('為替', lambda: get_fx(today), [])
    weather = safe('天気', get_weather, [])
    holidays, runs = safe('祝日', lambda: get_holidays(today), ([], []))
    news = {}
    for biz, qs in NEWS_QUERIES.items():
        items = []
        for lang, q in qs:
            items += safe(f'ニュース[{biz}] {q}', lambda: get_news(lang, q), [])
        uniq, seen = [], set()
        for n in sorted(items, key=lambda x: x['date'], reverse=True):
            if n['title'] not in seen:
                seen.add(n['title'])
                uniq.append(n)
        news[biz] = uniq[:12]
    food = safe('食材の値動き', get_food_prices, None)
    if food is None and os.path.exists(OUT):
        try:
            food = json.load(open(OUT, encoding='utf-8')).get('food')
        except Exception:
            food = None

    venues, venues_date = safe('パンダ営業候補地', get_venues, ([], ''))
    rivals = safe('競合ジム chocoZAP', lambda: get_chocozap(today), None)
    if rivals is None and os.path.exists(OUT):
        try:
            rivals = json.load(open(OUT, encoding='utf-8')).get('rivals')
        except Exception:
            rivals = None
    signals = build_signals(today, fx, weather, holidays, runs, news, venues, rivals, food)

    # 前回のデータが残っていて今回取れなかった項目は前回分を使う
    prev = {}
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding='utf-8') as f:
                prev = json.load(f)
        except Exception:
            prev = {}
    data = {
        'updated': datetime.now(JST).isoformat(timespec='minutes'),
        'today': ymd(today),
        'bases': [
            {'biz': 'serie', 'name': 'Lodgers Bldg SERIE', 'place': '那須塩原市中央町3-12', 'lat': KUROISO[0] + 0.004, 'lng': KUROISO[1] - 0.004},
            {'biz': 'larva', 'name': 'Honey LaRva 大田原店', 'place': '大田原市山の手1-7-7', 'lat': OTAWARA[0], 'lng': OTAWARA[1]},
            {'biz': 'larva', 'name': 'Honey LaRva 黒磯店', 'place': '那須塩原市中央町3-12', 'lat': KUROISO[0], 'lng': KUROISO[1]},
            {'biz': 'ura', 'name': 'レストラン Ura no kado', 'place': '那須塩原市中央町3-12', 'lat': URA[0], 'lng': URA[1]},
            {'biz': 'panda', 'name': 'なんだパンダ（移動販売）', 'place': '栃木・東京', 'lat': NASU[0] - 0.02, 'lng': NASU[1] + 0.03},
        ],
        'fx': fx or prev.get('fx', []),
        'weather': weather or prev.get('weather', []),
        'holidays': holidays or prev.get('holidays', []),
        'longWeekends': runs or prev.get('longWeekends', []),
        'news': {k: (v or prev.get('news', {}).get(k, [])) for k, v in news.items()},
        'signals': signals,
        'venues': venues,
        'venuesDate': venues_date,
        'rivals': rivals,
        'food': food,
        'larvaApprox': LARVA_APPROX,
        'errors': errors,
        'sources': [
            {'name': '為替: Frankfurter（欧州中央銀行 参照レート）', 'url': 'https://www.frankfurter.app/'},
            {'name': '天気: Open-Meteo', 'url': 'https://open-meteo.com/'},
            {'name': '祝日: 内閣府データ（holidays-jp）', 'url': 'https://holidays-jp.github.io/'},
            {'name': 'ニュース: Google ニュース', 'url': 'https://news.google.com/'},
            {'name': '候補地の位置: 国土地理院 住所検索', 'url': 'https://msearch.gsi.go.jp/'},
            {'name': '競合ジム: chocoZAP 公式サイトの店舗検索', 'url': 'https://chocozap.jp/studios/search/area/9'},
        ],
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print(f'✅ {len(signals)}件のシグナルを書き出しました → task-app/market-data.json')
    if errors:
        print(f'⚠️ 取得できなかった項目: {len(errors)}件')
    try:
        from activity_logger import log_activity
        log_activity('market_agent', 'マーケットインテル更新', f'{len(signals)}件')
    except Exception:
        pass


if __name__ == '__main__':
    main()
