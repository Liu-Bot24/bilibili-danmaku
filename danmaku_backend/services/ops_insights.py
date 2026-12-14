"""Operations insights. Aggregate identities never leave this module."""
from collections import Counter, defaultdict
from urllib.parse import urlsplit
import re

ID_RE = re.compile(r"^[0-9a-f]{32}$")
AI_KINDS = {
    'content_analysis': ('内容分析', '内置'), 'deep_analysis': ('深度分析', '内置'),
    'comment_analysis': ('评论联合分析', '内置'), 'full_analysis': ('全量综合分析', '内置'),
    'custom_content': ('内容分析', '自主'), 'custom_deep': ('深度分析', '自主'),
    'custom_comment': ('评论联合分析', '自主'), 'custom_full': ('全量综合分析', '自主'),
}


def clean_visit(value):
    if not isinstance(value, dict) or not ID_RE.fullmatch(str(value.get('id', ''))):
        return None
    def marker(key):
        v = str(value.get(key, ''))
        return v if re.fullmatch(r'[A-Za-z0-9_-]{1,80}', v) else ''
    try:
        host = urlsplit('https://' + str(value.get('source', ''))).hostname or ''
    except ValueError:
        host = ''
    if not re.fullmatch(r'[a-zA-Z0-9.-]{1,253}', host):
        host = ''
    path = str(value.get('entry', '/')).split('?', 1)[0].split('#', 1)[0]
    # Only known public landing surfaces; arbitrary inputs never become analytics dimensions.
    if path not in {'/', '/result', '/faq', '/plugin'}:
        path = '其他页面'
    try:
        first_seen_days = int(value.get('first_seen_days'))
    except (TypeError, ValueError):
        first_seen_days = None
    if first_seen_days is not None and not 0 <= first_seen_days <= 3650:
        first_seen_days = None
    return {'id': value['id'], 'source': host.lower() or '直接/未知', 'entry': path,
            'content': marker('content'), 'position': marker('position'), 'first_seen_days': first_seen_days}


def record_visit(conn, value, site, now, ip_hash, is_bot):
    visit = clean_visit(value)
    if not visit or is_bot:
        return None
    conn.execute('''INSERT OR IGNORE INTO ops_visits
        (site, visit_id, started_at, date, source_domain, entry_path, source_content, source_position, ip_hash, first_seen_days)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        (site, visit['id'], now.isoformat(timespec='seconds'), now.date().isoformat(),
         visit['source'], visit['entry'], visit['content'], visit['position'], ip_hash, visit['first_seen_days']))
    existing = conn.execute('SELECT ip_hash, started_at FROM ops_visits WHERE site=? AND visit_id=?',
                            (site, visit['id'])).fetchone()
    if not existing or existing['ip_hash'] != ip_hash:
        return None
    # Browser IDs are bounded to a day even when a client forges/retains an old ID.
    from datetime import datetime
    if not 0 <= (now - datetime.fromisoformat(existing['started_at'])).total_seconds() <= 86400:
        return None
    return visit['id']


def linked_visit(conn, visit_id, site, now, ip_hash):
    if not ID_RE.fullmatch(str(visit_id or '')):
        return None
    row = conn.execute('SELECT started_at, ip_hash FROM ops_visits WHERE site=? AND visit_id=?',
                       (site, visit_id)).fetchone()
    if not row or row['ip_hash'] != ip_hash:
        return None
    from datetime import datetime
    age = (now - datetime.fromisoformat(row['started_at'])).total_seconds()
    return visit_id if 0 <= age <= 86400 else None


def build_insights(conn, start, end, site, excluded, labels):
    clause = '' if site == 'all' else ' AND site = ?'
    args = (start, end) if site == 'all' else (start, end, site)
    known = {(r['site'], r['visit_id']): r for r in conn.execute('''SELECT * FROM ops_visits
        WHERE date >= ? AND date <= ?''' + clause, args) if r['ip_hash'] not in excluded}
    rows = conn.execute('''SELECT ts, category, site, bvid, analysis_id, ip_hash, visit_id
        FROM analytics_events WHERE date >= ? AND date <= ? AND is_bot=0''' + clause, args)
    ai_visits = defaultdict(set)
    unlinked_ai_requests = 0
    objects, raw = {}, Counter()
    eligible = linked = 0
    for r in rows:
        if r['ip_hash'] in excluded:
            continue
        cat = r['category']
        if cat in AI_KINDS:
            key = (r['site'], r['visit_id'])
            if key not in known:
                unlinked_ai_requests += 1
            elif r['ts'] >= known[key]['started_at']:
                ai_visits[key].add(AI_KINDS[cat][0])
        if cat == 'visit_start':
            continue
        if cat.startswith('click_'):
            raw[cat[6:]] += 1
        relevant = cat in AI_KINDS or cat in {'download_generate','subtitle_upload','comment_upload','report_save','report_view'} or cat.startswith('click_')
        if not relevant:
            continue
        eligible += 1
        aid = str(r['analysis_id'] or '')
        if not ID_RE.fullmatch(aid):
            continue
        linked += 1
        key = (r['site'] or 'unknown', aid)
        obj = objects.setdefault(key, {'materials':set(), 'modes':set(), 'providers':set(), 'shares':set(), 'bvids':set()})
        if r['bvid']:
            obj['bvids'].add(r['bvid'])
        if 'subtitle' in cat:
            obj['materials'].add('字幕操作')
        if 'comment_upload' in cat or cat in {'click_comment_file_selected','click_comment_upload_button_click'}:
            obj['materials'].add('评论操作')
        if cat in {'download_generate','click_parse_danmaku_click'}:
            obj['materials'].add('弹幕解析操作')
        if cat in AI_KINDS:
            mode, provider = AI_KINDS[cat]
            obj['modes'].add(mode)
            obj['providers'].add(provider)
        if cat in {'report_save','report_view'} or cat.startswith('click_share_'):
            obj['shares'].add(labels.get(cat[6:], cat) if cat.startswith('click_') else cat)
    # Group object combinations, not users or raw event frequency.
    combo = Counter()
    bv_combo = Counter()
    for (obj_site, _), obj in objects.items():
        signature = (obj_site, ' + '.join(sorted(obj['materials'])) or '未记录材料操作',
                     ' + '.join(sorted(obj['modes'])) or '未记录分析请求',
                     ' + '.join(sorted(obj['providers'])) or '—', bool(obj['shares']))
        combo[signature] += 1
        for bv in obj['bvids']:
            bv_combo[(bv, signature)] += 1
    def combo_row(sig, count, bvid=''):
        return dict(site=sig[0], materials=sig[1], modes=sig[2], providers=sig[3], share=sig[4], objects=count, bvid=bvid)
    channels = {}
    for key, v in known.items():
        group = (v['source_domain'], v['entry_path'], v['source_content'], v['source_position'])
        item = channels.setdefault(group, dict(source=group[0], entry=group[1], content=group[2], position=group[3], visits=0, ai_visits=0, modes=Counter()))
        item['visits'] += 1
        if key in ai_visits:
            item['ai_visits'] += 1
            item['modes'].update(ai_visits[key])
    first = conn.execute('SELECT MIN(started_at) FROM ops_visits').fetchone()[0]
    return {'objects':len(objects), 'eligible_events':eligible, 'linked_events':linked,
            'unlinked_events':eligible-linked,
            'combinations':[combo_row(k,v) for k,v in combo.most_common(30)],
            'by_bvid':[combo_row(k[1],v,k[0]) for k,v in bv_combo.most_common(60)],
            'raw_actions':[{'event':k,'name':labels.get(k,k),'count':v} for k,v in raw.most_common()],
            'acquisition':{'first_record_at':first, 'visits':len(known), 'ai_visits':len(ai_visits),
                'channels':sorted(channels.values(),key=lambda x:-x['visits'])[:30],
                'unlinked_ai_requests':unlinked_ai_requests}}
