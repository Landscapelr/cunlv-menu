# -*- coding: utf-8 -*-
"""村驴菜谱 JSONL → recipes.js 转换脚本（含食材归一化）

用法:
    python update_data.py [recipe_db.jsonl路径]   # 从上游 JSONL 重新生成（会再合并本地补充库）
    python enrich_data.py                          # 只给现有 recipes.js 补归一化字段

说明:
    1) 归一化(ings_norm)把食材变体合并为标准名（手枪鸡腿→鸡腿、五花肉馅→肉馅），
       供网页"冰箱选材"功能做精确匹配。归一化规则见 norms.py（两脚本共用）。
    2) 食材用量单位统一为克：斤/两/千克/公斤/kg/g → 克（如 半斤→250克、1千克→1000克）。
       水类（清水/温水/热水/凉水/开水/冰水等）例外：原用毫升/ml 的沿用毫升，原文字用克/g 的用克。
    3) 数据来源有两层：上游 Cunlv-Skill 的 recipe_db.jsonl（主库）+
       本仓库 data/recipe_db_extra.jsonl（补充库，字段/格式与上游完全一致）。
       合并时按 video_bvid 去重，主库优先——上游以后补齐了同一条，本地补充条目自动失效。
"""
import json, os, collections, sys, re
from datetime import date
import norms

# 用法: python update_data.py [recipe_db.jsonl路径]
# 默认从上游项目 clone 目录读取（../Cunlv-Skill/references/recipe_db.jsonl）
BASE = os.path.dirname(os.path.abspath(__file__))
SRC = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BASE, '..', 'Cunlv-Skill', 'references', 'recipe_db.jsonl')
EXTRA = os.path.join(BASE, 'data', 'recipe_db_extra.jsonl')
DST = os.path.join(BASE, 'data', 'recipes.js')


def load_rows(path):
    """逐行读取 JSONL，坏行跳过并打印原因。"""
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception as e:
                print("SKIP:", path, e)
    return rows


# 主库是外部依赖（上游仓库里的文件），缺了绝不能继续——
# 否则 recipes.js 会被重写成只剩补充库的几十道，把现有菜谱全部覆盖掉。
_main_rows = load_rows(SRC)
if not _main_rows:
    sys.exit(
        f"[中止] 主库为空或不存在: {SRC}\n"
        f"主库 recipe_db.jsonl 不在本仓库，需要通过以下任一方式提供:\n"
        f"  1) 把上游项目 clone 到与本仓库相邻的目录，使其位于 ../Cunlv-Skill/references/recipe_db.jsonl\n"
        f"  2) 显式传入路径: python update_data.py /path/to/recipe_db.jsonl\n"
        f"为避免覆盖现有 data/recipes.js，本次不生成任何文件。"
    )

recipes = []
seen_bvid = set()
stat = collections.Counter()

for path, label in ((SRC, "主库"), (EXTRA, "补充库")):
    rows = load_rows(path)
    new = 0
    for r in rows:
        bvid = r.get("video_bvid", "")
        if bvid and bvid in seen_bvid:
            stat["重复跳过"] += 1
            continue
        # 过滤广告和非菜谱
        if not r.get("is_recipe", True) or r.get("is_ad", False):
            stat["广告/非菜谱"] += 1
            continue
        if bvid:
            seen_bvid.add(bvid)
        recipes.append(r)
        new += 1
    print(f"{label} {os.path.basename(path)}: 读取 {len(rows)} 条，入库 {new} 条")

# 防误覆盖：新结果比现有 recipes.js 明显变少时中止（正常增补不会缩水）
if os.path.exists(DST):
    try:
        _old = open(DST, encoding="utf-8").read()
        _old_n = _old[_old.index("window.RECIPES = ") + 17:].rstrip().rstrip(";")
        _old_n = len(json.loads(_old_n))
    except Exception:
        _old_n = 0
    if _old_n and len(recipes) < _old_n * 0.9:
        sys.exit(
            f"[中止] 新结果 {len(recipes)} 道，比现有 {_old_n} 道少 10% 以上，疑似数据源不完整。\n"
            f"如果确实要减少菜谱，请先手动确认，或临时删除 data/recipes.js 后重跑。"
        )

# ===== 用量单位统一：斤/两/千克/公斤/kg/g → 克 =====
CN_DIG = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}


def _cn2num(s):
    s = s.strip()
    if s == '半':
        return 0.5
    if '十' in s:
        a, _, b = s.partition('十')
        tens = CN_DIG.get(a, 1) if a else 1
        ones = CN_DIG.get(b, 0) if b else 0
        return tens * 10 + ones
    if len(s) == 1:
        return CN_DIG.get(s)
    return None


def _fmt(n):
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return ('%.4f' % n).rstrip('0').rstrip('.')


_UNIT_NUM = r'(\d+(?:\.\d+)?|[一二两三四五六七八九十半]+)'
_CN_NUM_NO_LIANG = r'(\d+(?:\.\d+)?|[一二三四五六七八九十半]+)'


def normalize_amount_units(text):
    if not text:
        return text
    s = str(text)
    # 1) 千克/公斤/kg -> 克（含区间）
    s = re.sub(r'(\d+(?:\.\d+)?)\s*([-~～])\s*(\d+(?:\.\d+)?)\s*(?:千克|公斤|kg|KG|Kg)',
               lambda m: _fmt(float(m.group(1)) * 1000) + m.group(2) + _fmt(float(m.group(3)) * 1000) + '克', s)
    s = re.sub(r'(\d+(?:\.\d+)?)\s*(?:千克|公斤|kg|KG|Kg)',
               lambda m: _fmt(float(m.group(1)) * 1000) + '克', s)
    # 2) X斤Y两（如 5斤4两）
    s = re.sub(r'(\d+(?:\.\d+)?)斤(\d+(?:\.\d+)?)两',
               lambda m: _fmt((float(m.group(1)) + float(m.group(2)) / 10.0) * 500) + '克', s)
    # 3) 一斤二三两 口语区间
    s = s.replace('一斤二三两', '600~650克')
    # 4) 数字区间 + 斤（1.5-1.8斤 / 8-9斤 / 4~5斤）
    s = re.sub(r'(\d+(?:\.\d+)?)\s*([-~～])\s*(\d+(?:\.\d+)?)\s*斤',
               lambda m: _fmt(float(m.group(1)) * 500) + m.group(2) + _fmt(float(m.group(3)) * 500) + '克', s)
    # 5) 数字/中文数字 + 斤（半/多/多一点）
    def _jin(m):
        raw, extra = m.group(1), m.group(2) or ''
        n = float(raw) if re.match(r'^\d', raw) else _cn2num(raw)
        if n is None:
            return m.group(0)
        if extra == '半':
            return _fmt((n + 0.5) * 500) + '克'
        if extra == '多':
            return _fmt(n * 500) + '多克'
        return _fmt(n * 500) + '克' + extra
    s = re.sub(_UNIT_NUM + r'斤(半|多一点|多)?', _jin, s)
    # 6) 数字/中文数字+两（如 2两、二两、八两、半两）→ 克
    def _liang(m):
        raw = m.group(1)
        n = float(raw) if re.match(r'^\d', raw) else _cn2num(raw)
        return m.group(0) if n is None else _fmt(n * 50) + '克'
    s = re.sub(_CN_NUM_NO_LIANG + r'两', _liang, s)
    # 7) g/G -> 克（不动 kg，已在上一步处理）
    s = re.sub(r'(\d+(?:\.\d+)?)\s*[gG](?![a-zA-Z])', lambda m: m.group(1) + '克', s)
    # 7b) ml/mL -> 毫升（统一写法，毫升不转克）
    s = re.sub(r'(\d+(?:\.\d+)?)\s*(?:ml|mL|ML|Ml)(?![a-zA-Z])', r'\1毫升', s)
    # 8) 毫升/ ml 括号里重复的克重：3500ml（3500克，约6瓶） -> 3500ml（约6瓶）
    s = re.sub(r'(\d+(?:\.\d+)?)(ml|毫升)\s*[（(]\1克(?:[，,]\s*([^（）()]*))?[）)]',
               lambda m: m.group(1) + m.group(2) + (('（' + m.group(3) + '）') if m.group(3) else ''), s)
    # 9) 重复克重：X克/X克、约X克/X克、4000-4500克（4000-4500克）
    s = re.sub(r'(\d+(?:\.\d+)?克)\s*[/／]\s*\1', r'\1', s)
    s = re.sub(r'约?(\d+(?:\.\d+)?克)\s*[/／]\s*约?\1', r'\1', s)
    s = re.sub(r'(\d+(?:\.\d+)?(?:[-~～]\d+(?:\.\d+)?)?)克\s*[（(]\1克[）)]', r'\1克', s)

    # 10) 主值 X克（[约]X克[，备注]） -> X克（备注）
    def _clean_paren(m):
        base, inner = m.group(1), m.group(2)
        parts = re.split(r'[，,]\s*', inner, maxsplit=1)
        head = parts[0].strip().lstrip('约').replace(' ', '')
        tail = parts[1] if len(parts) > 1 else ''
        head = re.sub(r'(\d+(?:\.\d+)?)克\s*[/／]\s*\1克', r'\1克', head)
        nums = re.findall(r'\d+(?:\.\d+)?', head)
        if nums and all(abs(float(x) - float(base)) < 1e-6 for x in nums) and '克' in head and not re.search(r'[^\d.克/／ ]', head):
            return base + '克' + (('（' + tail + '）') if tail else '')
        return m.group(0)
    for _ in range(3):
        s = re.sub(r'(\d+(?:\.\d+)?)克\s*[（(]([^（）()]*)[）)]', _clean_paren, s)
    return s

# 统一用量单位（只改 ingredients[].amount）
for r in recipes:
    for x in r.get("ingredients", []):
        if x.get("amount"):
            x["amount"] = normalize_amount_units(x["amount"])

# 加 id + 归一化字段
for i, r in enumerate(recipes, 1):
    r["id"] = i
    r["_tags"] = r.get("tags", [])
    r["_ing"] = [x.get("name", "") for x in r.get("ingredients", [])]
    # 食材归一化（冰箱选材功能依赖）
    ings = []
    for x in r.get("ingredients", []):
        n = norms.norm(x.get("name", ""))
        if not norms.is_non_shop(x.get("name", "")) and not norms.is_non_shop(n):
            ings.append(n)
    seen = set()
    r["ings_norm"] = [i for i in ings if not (i in seen or seen.add(i))]

# 统计
print("总菜谱:", len(recipes))
print("跳过:", dict(stat))
all_tags = collections.Counter()
all_ing = collections.Counter()
for r in recipes:
    for t in r.get("tags", []):
        all_tags[t] += 1
    for x in r.get("ingredients", []):
        all_ing[x.get("name", "")] += 1
print("标签种类:", len(all_tags))
print("食材种类:", len(all_ing))
print("\nTop 30 标签:")
for t, c in all_tags.most_common(30):
    print(f"  {t}: {c}")

os.makedirs(os.path.dirname(DST), exist_ok=True)
with open(DST, "w", encoding="utf-8") as f:
    f.write("// 村驴菜谱库数据 (自动生成, 勿手改)\n")
    f.write(f"// 生成时间: {date.today().isoformat()} (含食材归一化 ings_norm)\n")
    f.write("window.RECIPES = ")
    json.dump(recipes, f, ensure_ascii=False)
    f.write(";\n")
print("\n输出:", DST, os.path.getsize(DST), "bytes")
