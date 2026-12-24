"""Local deterministic text matching and removal. No external calls, no timeline writes."""
import argparse
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
WORDS = SKILL / 'brand' / '限流词.json'
WORDS_REL = 'brand/限流词.json'
MY_WORDS_NAME = '我的限流词.txt'          # 和词表同目录：主人自己加的词（一行一个，可写「词 | 严重度 | 判断要点」）
MY_WHITE_NAME = '我的白名单.txt'          # 和词表同目录：主人不想删的说法（一行一个）
MY_CAT = '主人加的'
MY_CAT_NOTE = '主人点名不想出现在屏幕文字里的词；按每个词写的判断要点判断，没写就看这个词在这句话里是不是在碰平台的敏感点'
LEVEL_ALIAS = {'高': '高', '中': '中', '低': '低', '必删': '高', '删': '高', 'high': '高', 'mid': '中', 'medium': '中', 'low': '低',
               'h': '高', 'm': '中', 'l': '低'}
REVIEW = Path('work') / '限流词复核.json'
REPORT_MD = Path('work') / '限流词报告.md'
REPORT_JSON = Path('work') / '限流词报告.json'
LEVELS = ('高', '中', '低')

# 繁体 → 简体（只收词表里会用到的字；ASR 和 AI 写的字都是简体，这里防主人/素材里混进繁体）
_T2S = ('號号鏈链掃扫碼码領领費费購购買买單单搶抢價价錢钱賺赚醫医療疗藥药國国級级頂顶絕绝對对網网寶宝關关註注評评論论區区'
        '聯联繫系係系導导讓让給给這这個个們们東东貓猫閒闲鹹咸紅红書书視视頻频嗶哔點点擊击發发優优時时動动獎奖轉转帶带貨货團团'
        '減减開开門门與与師师課课訓训練练營营員员識识長长別别進进羣群電电話话訊讯盤盘雲云資资贈赠當当頭头條条獨独選选遙遥壓压'
        '無无敵敌極极終终萬万軍军歷历創创實实穩稳賠赔險险財财務务變变現现輕轻結结癒愈壯壮壽寿強强處处讚赞雙双鍵键連连傭佣請请'
        '兌兑換换報报諮咨詢询簡简復复詞词絲丝場场獲获後后臺台車车黃黄櫥橱誇夸裡里裏里歡欢熱热銷销徑径巔巅邊边聽听說说還还'
        '眾众衆众來来戶户號号見见覺觉為为麼么種种讓让紹绍錯错證证頁页寫写權权飛飞廣广告告惠惠劃划贊赞應应該该體体驗验標标準准幣币圓圆')
T2S = {_T2S[i]: _T2S[i + 1] for i in range(0, len(_T2S) - 1, 2) if _T2S[i] != _T2S[i + 1]}
# 字中间插的这些符号不影响命中（「微 信」「V.X」「加-V」）；句读标点（，。！？、；：）不跳过，当边界
SEP = set(' \t\u3000\u00a0\u200b\u200c\u200d\ufeff·•・.-_*~|/\\^`\'"')
PUNCT = '，。！？、；：,.!?;:…—~·'
OPEN = '（(【「『“《〈"\''
CLOSE = '）)】」』”》〉"\''
# 删完只剩这些就算无意义残片（贪心从长到短剥掉，剥完为空 → 整条不显示）
FILLER = sorted('''的 了 吧 呢 啊 哦 呀 嘛 哈 嗯 呗 啦 么 噢 喔 诶 欸 哎 哟 喽 咯 就 也 还 都 和 跟 与 及 或 在 是 我 你 他 她 它
我们 你们 他们 大家 这 那 这个 那个 这里 那里 一下 一个 个 去 来 给 把 被 就是 然后 还有 可以 直接 赶紧 快 马上 立刻 现在
上 到 里 下 要 想 让 一起 请 记得 一定 都可以 哦哦 好 好的 对 嗯嗯 啊啊 加 找 点 戳 看 拿 领 等 先 再 后 前 有 没有 没'''.split(),
                key=len, reverse=True)


# ---------------- 词表 ----------------
def norm_stream(s):
    """原文 → [(规范化后的字, 原文下标)]：NFKC（全角转半角）、小写、繁转简，去掉夹在字中间的符号。"""
    out = []
    for i, ch in enumerate(str(s)):
        for c in unicodedata.normalize('NFKC', ch).lower():
            if c in SEP:
                continue
            out.append((T2S.get(c, c), i))
    return out


def norm(s):
    return ''.join(c for c, _ in norm_stream(s))


def _alnum(c):
    return c.isascii() and c.isalnum()


def _txt_lines(path):
    """主人的 txt：[(行号, 内容)]，跳过空行和 # 开头的注释行；行尾「 # 注释」也去掉。"""
    p = Path(path)
    if not p.is_file():
        return []
    out = []
    for n, line in enumerate(p.read_text('utf-8-sig', errors='replace').splitlines(), 1):
        s = re.sub(r'\s+#.*$', '', line).strip()
        if s and not s.startswith('#'):
            out.append((n, s))
    return out


def read_my_words(path):
    """我的限流词.txt → ([{词, 严重度, 说明}], [提醒])。一行一个词，可写「词 | 严重度 | 判断要点」；严重度不写 = 高（直接删）。
    一行里用顿号/逗号写了好几个词也认（同一个严重度）。写错的严重度按「高」并提醒，不让整条流水线停下。"""
    rows, warns = [], []
    for n, s in _txt_lines(path):
        parts = [x.strip() for x in re.split(r'[|｜]', s)]
        lv_raw = parts[1] if len(parts) > 1 and parts[1] else '高'
        lv = LEVEL_ALIAS.get(lv_raw.lower(), LEVEL_ALIAS.get(lv_raw))
        if lv is None:
            warns.append(f'{Path(path).name} 第 {n} 行「{s}」的严重度「{lv_raw}」看不懂（只能写 高/中/低），先按「高」处理')
            lv = '高'
        note = '｜'.join(parts[2:]).strip()
        for w in re.split(r'[、，,；;]', parts[0]):
            if w.strip():
                rows.append({'词': w.strip(), '严重度': lv, '说明': note, '_行': n})
    return rows, warns


def read_my_white(path):
    return [w.strip() for _, s in _txt_lines(path) for w in re.split(r'[、，,；;]', s) if w.strip()]


def _entry(it, cat, dlv, targets):
    it = {'词': it} if isinstance(it, str) else dict(it)
    w = str(it['词']).strip()
    lv = it.get('严重度', dlv)
    if lv not in LEVELS:
        raise SystemExit(f'限流词「{w}」的严重度 {lv} 不对，只能是 高/中/低')
    plat = set(it.get('平台') or ['全部'])
    if '全部' not in plat and targets and not plat & targets:
        return None                                       # 只在别的平台限流，这次发的平台都不管
    forms = sorted({norm(f) for f in [w] + list(it.get('变体') or []) if norm(f)}, key=lambda f: (-len(f), f))   # 定序：指纹要跨进程一致
    if not forms:
        return None
    return dict(word=w, key=norm(w), cat=cat, level=lv, forms=forms,
                white=[norm(x) for x in it.get('白名单') or [] if norm(x)],
                regex=[re.compile(r) for r in it.get('正则') or []], note=it.get('说明', ''))


def owner_files(path=WORDS):
    """和词表同目录的两个主人文件（不存在也返回路径）。"""
    p = Path(path)
    return p.with_name(MY_WORDS_NAME), p.with_name(MY_WHITE_NAME)


def load(path=WORDS):
    """读词表 → dict(entries=[...], white=[全局白名单规范化], targets=[...], hash=词表指纹)。
    合并三份：path（种子词表 JSON）+ 同目录 我的限流词.txt + 我的白名单.txt。
    JSON 词条可以是字符串（用类别默认严重度）或 {词, 变体, 严重度, 白名单, 平台, 正则, 说明}。
    主人的词和 JSON 里的词重了：JSON 的变体/白名单保留，严重度和判断要点以主人写的为准。"""
    raw = json.loads(Path(path).read_text('utf8'))
    targets = set(raw.get('目标平台') or [])
    my_words, my_white = owner_files(path)
    mine, warns = read_my_words(my_words)
    for w in warns:
        print('限流词：' + w, file=sys.stderr)
    entries, seen = [], {}
    cats = {MY_CAT: MY_CAT_NOTE}
    for cat, body in raw['类别'].items():
        cats[cat] = body.get('说明', '')
        dlv = body.get('默认严重度', '中')
        for it in body.get('词', []):
            e = _entry(it, cat, dlv, targets)
            if e and e['key'] not in seen:
                seen[e['key']] = e
                entries.append(e)
    for it in mine:
        e = _entry({k: v for k, v in it.items() if not k.startswith('_')}, MY_CAT, '高', targets)
        if not e:
            continue
        old = seen.get(e['key'])
        if old:                                           # 种子词表里已有：只改严重度（和判断要点）
            old['level'], old['mine'] = e['level'], True
            old['note'] = e['note'] or old['note']
        else:
            e['mine'] = True
            seen[e['key']] = e
            entries.append(e)
    first = {}
    for e in entries:
        for f in e['forms']:
            first.setdefault(f[0], []).append((f, e))
    for v in first.values():
        v.sort(key=lambda x: len(x[0]), reverse=True)
    white = [norm(x) for x in list(raw.get('全局白名单') or []) + read_my_white(my_white) if norm(x)]
    # 指纹只看真正影响删除的内容（注释、排版改了不变）：渲染时和 timeline 里记的对不上 = 清洗后词表改过
    sig = json.dumps([[(e['key'], e['level'], sorted(e['forms']), sorted(e['white']), [r.pattern for r in e['regex']]) for e in entries],
                      sorted(white), sorted(targets)], ensure_ascii=False)
    return dict(entries=entries, first=first, white=white, targets=sorted(targets), version=raw.get('版本', ''), cats=cats,
                hash=hashlib.sha1(sig.encode('utf8')).hexdigest()[:12], mine=sum(1 for e in entries if e.get('mine')))


_LEX = {}


def _mtime(p):
    try:
        return Path(p).stat().st_mtime_ns
    except OSError:
        return 0


def lexicon(path=WORDS):
    """带缓存的 load：三份文件任何一份改了（mtime 变了）就重读，主人改完保存下一次调用就生效。"""
    p = Path(path)
    k = (str(p),) + tuple(_mtime(f) for f in (p, *owner_files(p)))
    if k not in _LEX:
        _LEX.clear()
        _LEX[k] = load(p)
    return _LEX[k]


def _spans(ns, phrase):
    out, i = [], ns.find(phrase)
    while i >= 0:
        out.append((i, i + len(phrase)))
        i = ns.find(phrase, i + 1)
    return out


def find(text, lex=None):
    """找命中：[dict(entry, a, b(原文下标，左闭右开), s0, s1(规范化串下标), hit=原文片段)]，从左到右、同起点取最长；
    被前一个命中整个包住的不算，部分重叠的都留（「评论区扣」+「扣1」删的时候合并）。"""
    lex = lex or lexicon()
    st = norm_stream(text)
    ns = ''.join(c for c, _ in st)
    if not ns:
        return []
    gwhite = [sp for w in lex['white'] for sp in _spans(ns, w)]
    cands = []
    for i, c in enumerate(ns):
        for f, e in lex['first'].get(c, ()):
            j = i + len(f)
            if ns.startswith(f, i) and not (_alnum(f[0]) and i > 0 and _alnum(ns[i - 1])) \
                    and not (_alnum(f[-1]) and j < len(ns) and _alnum(ns[j])):
                cands.append((i, j, e))
    for e in lex['entries']:
        for rx in e['regex']:
            cands += [(m.start(), m.end(), e) for m in rx.finditer(ns) if m.end() > m.start()]
    hits, end = [], 0
    for i, j, e in sorted(cands, key=lambda x: (x[0], -(x[1] - x[0]))):
        if j <= end:                                  # 整个落在前一个命中里面（「加微信」里的「微信」）
            continue
        white = gwhite + [sp for w in e['white'] for sp in _spans(ns, w)]
        if any(a <= i and j <= b for a, b in white):
            continue
        a, b = st[i][1], st[j - 1][1] + 1
        hits.append(dict(entry=e, a=a, b=b, s0=i, s1=j, hit=str(text)[a:b]))
        end = j
    return hits


def point(e, lex):
    """给模型的判断要点：词自己的说明，没有就用类别说明。"""
    return e.get('note') or (lex.get('cats') or {}).get(e['cat'], '')


# ---------------- 删除 + 整理 ----------------
def _cjk(c):
    return bool(c) and ('\u4e00' <= c <= '\u9fff' or '\u3400' <= c <= '\u4dbf')


def _tidy_line(s):
    # 删除点（\x00）两边的空格：两边都是英文/数字留一个空格，否则去掉
    def junction(m):
        L = m.string[m.start() - 1] if m.start() else ''
        R = m.string[m.end()] if m.end() < len(m.string) else ''
        if _alnum(L) and _alnum(R):
            return ' '
        # 一边是英文/数字、原来就隔着空格（「用 Claude 加微信 写代码」）：留一个空格
        return ' ' if (_alnum(L) or _alnum(R)) and L.strip() and R.strip() and m.group(0).strip('\x00') else ''
    s = re.sub(r'[ \t\u3000]*\x00[ \t\u3000\x00]*', junction, s)
    for o, c in zip(OPEN, CLOSE):                                   # 空括号、空引号
        s = re.sub(re.escape(o) + r'[\s，、,]*' + re.escape(c), '', s)
    s = re.sub(r'([，、；：,;:])[\s，、；：,;:]+', r'\1', s)          # 连着的逗号顿号
    s = re.sub(r'[，、；：,;:\s]+([。！？!?…])', r'\1', s)             # 逗号后面紧跟句号
    s = re.sub(r'([。！？!?])\s*[。]+', r'\1', s)
    s = re.sub(r'^[\s，、；：。,;:.）)】」』”》]+', '', s)              # 行首的残留标点
    s = re.sub(r'[\s，、；：,;:（(【「『“《]+$', '', s)                 # 行尾的逗号（字幕规则：行尾逗号句号去掉）
    s = re.sub(r'[ \t\u3000]{2,}', ' ', s).strip()
    return s


def core(s):
    return ''.join(c for c in str(s) if c.isalnum())


def meaningless(rest, removed):
    """删完剩下的是不是无意义残片。"""
    c = core(rest)
    if not c:
        return True
    left = c
    changed = True
    while left and changed:
        changed = False
        for f in FILLER:
            if left.startswith(f):
                left, changed = left[len(f):], True
                break
    if not left:
        return True
    if len(c) <= 1:
        return True
    return len(c) <= 2 and removed >= 2 * len(c)


def apply_hits(text, dels):
    """按要删的原文区间 [(a,b)] 删掉并整理。返回 (删后文字, 是否无意义残片)。"""
    if not dels:
        return text, False
    s = str(text)
    out, last = [], 0
    for a, b in sorted(dels):
        if a < last:
            a = last
        out.append(s[last:a])
        out.append('\x00')
        last = max(last, b)
    out.append(s[last:])
    res = '\n'.join(x for x in (_tidy_line(line) for line in ''.join(out).split('\n')) if core(x))
    removed = len(core(s)) - len(core(res))
    return res, meaningless(res, removed)


# ---------------- 复核 ----------------
def rkey(entry, source):
    return f'{entry["key"]}|{norm(source)}'


def decide(hit, source, decisions):
    """返回 (决定 删/留/整条不显示, 依据)。"""
    e = hit['entry']
    if e['level'] == '高':
        return '删', '必删（高）'
    d = (decisions or {}).get(rkey(e, source))
    if d and d.get('决定') in ('删', '留', '整条不显示'):
        return d['决定'], ('复核' + ('（人工）' if d.get('模型') in ('人工', 'manual') else '') + f'：{d.get("理由", "")}').rstrip('：')
    return ('删', '未复核·默认删（中）') if e['level'] == '中' else ('留', '未复核·默认留（低）')


def clean_text(text, decisions=None, lex=None):
    """一段屏幕文字 → (删后文字, 是否整条不显示, 命中明细)。明细：[{词, 命中, 类别, 严重度, 决定, 依据}]。"""
    hits = find(text, lex)
    dels, rows, drop = [], [], False
    for h in hits:
        d, why = decide(h, text, decisions)
        e = h['entry']
        rows.append({'词': e['word'], '命中': h['hit'], '类别': e['cat'], '严重度': e['level'], '决定': d, '依据': why, '_k': e['key']})
        if d in ('删', '整条不显示'):
            dels.append((h['a'], h['b']))
        drop = drop or d == '整条不显示'
    out, frag = apply_hits(text, dels)
    if drop or frag:
        return '', True, rows
    return out, False, rows


def prompt_block(lex=None):
    """生成封面字、文案前塞给模型的一段话：要避开的词（高 = 一个都不能出现，中 = 看语境）。低风险的不列，免得束手束脚。"""
    lex = lex or lexicon()
    by = {}
    for e in lex['entries']:
        if e['level'] in ('高', '中') and not e['regex']:
            by.setdefault(e['level'], {}).setdefault(e['cat'], []).append(e['word'])
    out = [f'【限流词】这些文字要发到{"、".join(lex["targets"])}，下面是本项目风险词表，不代表平台官方规则或结果保证。只用于中文或中英混合封面字、标题、正文、标签；纯英文封面和文案不查该中文词表。中文表达避免风险表述、确保意思不变：',
           '- 必须避开（一个都不能出现，包括谐音、拼音、字中间加符号）：']
    out += [f'  · {cat}：{"、".join(ws)}' for cat, ws in by.get('高', {}).items()]
    out += ['  · 也不要出现手机号、QQ 号、微信号这类联系方式。',
            '- 看语境（营销、引流、夸大宣传、承诺收益、敏感话题的语境里避开；正常描述事实可以用，拿不准就换说法）：']
    out += [f'  · {cat}：{"、".join(ws)}' for cat, ws in by.get('中', {}).items()]
    return '\n'.join(out)
