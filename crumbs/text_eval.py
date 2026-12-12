"""Cross-language retrieval probes. Only aggregate rankings leave the evaluator."""
from collections import defaultdict
import json
import statistics
import time

import numpy as np

from .photo_search import folded
from .text_encoder import Encoder


# Original synthetic retrieval targets. These are examples of relevant
# readings, not a dictionary for rewriting queries or labeling real photos.
PAIRS = tuple(tuple(line.split("|")) for line in """grilled eel over rice|鰻重
breaded pork cutlet|とんかつ
grilled chicken skewers|焼き鳥
raw tuna slices|マグロの刺身
cold buckwheat noodles|ざるそば
thick wheat noodles|うどん
rice omelet|オムライス
beef rice bowl|牛丼
rice ball|おにぎり
green tea ice cream|抹茶アイス
fried chicken|鶏の唐揚げ
salmon roe|イクラ
salted grilled mackerel|鯖の塩焼き
fried octopus balls|たこ焼き
egg custard|茶碗蒸し
fried tofu|揚げ出し豆腐
fried shrimp|エビフライ
sea urchin|ウニ
plum wine|梅酒
matcha parfait|抹茶パフェ
soup dumplings|小籠包
beef noodle soup|牛肉麵
scallion pancake|蔥油餅
braised pork rice|滷肉飯
bubble milk tea|珍珠奶茶
chili oil wontons|紅油抄手
roast duck|烤鴨
egg tart|蛋撻
hot and sour soup|酸辣湯
pineapple cake|鳳梨酥
kimchi stew|김치찌개
barbecue pork belly|삼겹살
spicy rice cakes|떡볶이
cold noodles|냉면
marinated grilled beef|불고기
airport departure gate|搭乗口
train ticket|鉄道の乗車券
hotel front desk|ホテルのフロント
subway station|地鐵站
luggage storage|手荷物預かり所
ferry terminal|渡輪碼頭
boarding pass|搭乗券
seat reservation|座席指定
botanical garden|植物園
hot spring|温泉
castle ruins|城跡
lighthouse|燈塔
aquarium|水族館""".splitlines())

MORE = tuple(tuple(line.split("|")) for line in """eel|うなぎ
eel|鰻
unagi|うなぎ
unagi|鰻
beef|牛肉
pork|豚肉
chicken|鶏肉
salmon|サーモン
fried rice|炒飯
gyoza|餃子
tofu|豆腐
ramen|ラーメン
sushi|寿司
dumplings|餃子
miso soup|味噌汁
rice|ご飯
white rice|白飯
shrimp|海老
pizza|ピザ
bread|パン
omelet|オムレツ
pork cutlet|とんかつ
fried chicken|唐揚げ
octopus|たこ
matcha|抹茶
green tea|緑茶
beer|ビール
coffee|コーヒー
tea|お茶
rice bowl|丼
ice cream|アイスクリーム
curry rice|カレーライス
cold noodles|冷麺
udon|うどん
soba|そば
noodles|麺
fish|魚
tuna|マグロ
hot pot|火鍋
fried egg|目玉焼き
dumplings|水餃
soup|スープ
beef noodles|牛肉麵
roast pork|叉燒
grilled chicken|焼き鳥
sashimi|刺身
potato salad|ポテトサラダ
oyster|牡蠣
steak|ステーキ
pancake|パンケーキ""".splitlines())


def _summary(ranks):
    return {"queries": len(ranks), "median_rank": statistics.median(ranks) if ranks else None,
            **{f"top{k}": sum(r <= k for r in ranks) for k in (1, 5, 24)}}


def _score(encoder, terms, targets):
    """Count each query once, using the first relevant reading in a stable order."""
    if not targets:
        return {"terms": len(terms), "ranked": _summary([]), "nonliteral": _summary([])}
    queries = encoder.encode(list(targets), query=True)
    docs = encoder.encode(terms)
    ranks, nonliteral = [], []
    for (phrase, gold), query in zip(targets.items(), queries, strict=True):
        words = phrase.split()
        rank = 0
        for i, pos in enumerate(np.argsort(-(docs @ query), kind="stable"), 1):
            term = terms[pos]
            if not all(w in term for w in words):
                rank += 1
            if term in gold:
                ranks.append(i)
                nonliteral.append(rank)
                break
    return {"terms": len(terms), "ranked": _summary(ranks), "nonliteral": _summary(nonliteral)}


def archive(conn, encoder):
    """A term can have many translations. Never score a missing target as an error."""
    terms = set()
    for row in conn.execute("SELECT data_json FROM current_extraction"):
        for dish in json.loads(row[0]).get("dish_candidates") or ():
            if text := " ".join((dish.get("name") or "").split()):
                terms.add(folded(text))
    targets = defaultdict(set)
    for left, right in PAIRS + MORE:
        for query, goal in ((left, right), (right, left)):
            if folded(goal) in terms:
                targets[folded(query)].add(folded(goal))
    return _score(encoder, sorted(terms), targets)


def evaluate(conn):
    start = time.perf_counter()
    encoder = Encoder()
    loaded = time.perf_counter()
    first = {a: {b} for a, b in PAIRS}
    reverse = {b: {a} for a, b in PAIRS}
    report = {"precision": encoder.precision,
              "from_english": _score(encoder, sorted(reverse), first)["ranked"],
              "to_english": _score(encoder, sorted(first), reverse)["ranked"]}
    before = time.perf_counter()
    report["dish_readings"] = archive(conn, encoder)
    report["seconds"] = {"load": round(loaded - start, 2), "sample": round(before - loaded, 2),
                         "archive": round(time.perf_counter() - before, 2)}
    return report
