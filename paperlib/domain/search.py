"""内存倒排索引（移植自 Sci-lib server/search.js）。

字段权重：标题 > 作者/标签 > 摘要 > 期刊/笔记 > 其他；短语整体命中额外加分。
中文没有空格，靠 bigram 定位。

普通多词查询按「搜索引擎式」相关性排序：命中任一词即可返回（并集），
用 IDF（罕见词权重更高）× 覆盖度协调因子 coord 打分，全词命中额外加权，
原样短语整体命中再加分 —— 所以全命中会自然排在最前。
显式布尔（AND/OR/NOT/引号/字段限定）仍由 query.py 的精确求值保证严格语义。
"""
from __future__ import annotations

import math

from shared.pure.text import query_terms, tokenize

FIELD_WEIGHTS = {
    "title": 10,
    "authors": 6,
    "tags": 7,
    "summary": 4,
    "summaryZh": 3.5,
    "aiSummary": 3,
    "keywords": 5,
    "notes": 2.5,
    "venue": 3,
    "publisher": 2,
    "volume": 1,
    "doi": 2,
    "extra": 1,
}
INDEX_FIELDS = list(FIELD_WEIGHTS.keys())

# 全词命中（查询里每个词都在该文献中命中）的总额外加权
FULL_HIT_BOOST = 1.45
# 覆盖度协调因子：命中词数占比越低，分数衰减越多
COORD_FLOOR = 0.34


def _doc_from_paper(paper):
    return {
        "title": paper.get("title") or "",
        "authors": " ".join(paper.get("authors") or []),
        "tags": " ".join(paper.get("tags") or []),
        "summary": paper.get("summary") or "",
        "summaryZh": paper.get("summaryZh") or "",
        "aiSummary": paper.get("aiSummary") or "",
        "keywords": " ".join(paper.get("keywords") or []),
        "notes": "\n".join(filter(None, (paper.get("notes"), (paper.get("endnote") or {}).get("notes")))),
        "venue": paper.get("venue") or "",
        "publisher": paper.get("publisher") or "",
        "volume": paper.get("volume") or "",
        "doi": paper.get("doi") or "",
        "extra": " ".join(str(x) for x in [
            paper.get("year"), paper.get("type"), paper.get("url"),
            paper.get("bibtexKey"), paper.get("status"),
        ] if x),
    }


def _token_key(field, token):
    return field + "\u0000" + token


class SearchIndex:
    def __init__(self):
        self.docs = {}
        self.postings = {}
        # token -> 包含它的文献数（跨字段去重），用于 IDF 打分
        self.df = {}

    def set(self, paper):
        self.remove(paper.get("id"))
        fields = _doc_from_paper(paper)
        sets = {}
        length = 0
        for field in INDEX_FIELDS:
            tokens = set(tokenize(fields.get(field)))
            sets[field] = tokens
            length += len(tokens)
            for token in tokens:
                key = _token_key(field, token)
                bucket = self.postings.setdefault(key, {})
                bucket[paper.get("id")] = FIELD_WEIGHTS[field]
        tokens = set()
        for field_tokens in sets.values():
            tokens.update(field_tokens)
        for token in tokens:
            self.df[token] = self.df.get(token, 0) + 1
        self.docs[paper.get("id")] = {
            "fields": sets,
            "tokens": tokens,
            "haystack": " \u0001 ".join(fields[f] for f in INDEX_FIELDS).lower(),
            "length": length,
        }

    def remove(self, paper_id):
        doc = self.docs.get(paper_id)
        if not doc:
            return
        for field in INDEX_FIELDS:
            for token in doc["fields"].get(field, ()):
                key = _token_key(field, token)
                bucket = self.postings.get(key)
                if not bucket:
                    continue
                bucket.pop(paper_id, None)
                if not bucket:
                    self.postings.pop(key, None)
        for token in doc.get("tokens") or ():
            left = self.df.get(token, 0) - 1
            if left > 0:
                self.df[token] = left
            else:
                self.df.pop(token, None)
        self.docs.pop(paper_id, None)

    def _match_token(self, token):
        """查一个查询词命中的 (paper_id, 字段权重, 折扣系数)。

        先按整词精确查；**整词一个都没命中**时才放宽成「前缀 > 子串」，
        这样 "cucur" 也能命中索引里的 "cucurbiturils"，而精确命中的排序权重不受影响。
        放宽只在精确零命中时发生，常用词的查询路径不会变慢。
        """
        hits = []
        exact = False
        for field in INDEX_FIELDS:
            bucket = self.postings.get(_token_key(field, token))
            if not bucket:
                continue
            exact = True
            factor = 1.0 if len(token) > 1 else 0.35
            for paper_id, weight in bucket.items():
                hits.append((paper_id, weight, factor))
        # 单字不做模糊：会把整库都捞出来，反而更糟
        if exact or len(token) < 2:
            return hits
        for key, bucket in self.postings.items():
            _, _, word = key.partition("\u0000")
            if word.startswith(token):
                factor = 0.7          # 前缀命中：接近整词，但要排在精确命中后面
            elif token in word:
                factor = 0.45         # 词内子串：更弱
            else:
                continue
            for paper_id in bucket:
                hits.append((paper_id, bucket[paper_id], factor))
        return hits

    def _idf(self, token):
        """罕见词权重：ln(1 + N / (1 + df))，常见词接近 0、罕见词明显更大。"""
        total = len(self.docs)
        if total <= 0:
            return 1.0
        return math.log(1.0 + total / float(1 + self.df.get(token, 0)))

    def search(self, query):
        """返回 [{id, score}] 按分数降序；空查询返回 None（表示不过滤）。"""
        terms = query_terms(query)
        if not terms:
            return None
        per_term = []
        for term in terms:
            tokens = tokenize(term)
            if not tokens:
                continue
            unique = list(dict.fromkeys(tokens))
            bigrams = [t for t in unique if len(t) > 1]
            hit = {}
            for token in unique:
                idf = self._idf(token)
                for paper_id, weight, factor in self._match_token(token):
                    entry = hit.setdefault(paper_id, {"total": 0.0, "matched": set()})
                    entry["total"] += weight * factor * idf
                    entry["matched"].add(token)
            accepted = {}
            for paper_id, entry in hit.items():
                if len(bigrams) >= 2:
                    if not all(b in entry["matched"] for b in bigrams):
                        continue
                elif len(bigrams) == 1:
                    if bigrams[0] not in entry["matched"]:
                        continue
                coverage = len(entry["matched"]) / float(len(unique))
                accepted[paper_id] = entry["total"] * (0.6 + coverage * coverage * 0.9)
            if not accepted and len(bigrams) >= 2:
                # 中文长词（无空格、靠 bigram 定位）严格「全 bigram 命中」常常落空：
                # 查「单原子催化」匹配不到「单原子电催化剂」——中间多了一个「电」字就断链。
                # 这里按同一套「交集为空退化为并集」的思路放宽：任一 bigram 命中就算，
                # 分数打个 8 折，保证排在严格命中之后。
                for paper_id, entry in hit.items():
                    coverage = len(entry["matched"]) / float(len(unique))
                    accepted[paper_id] = entry["total"] * (0.6 + coverage * coverage * 0.9) * 0.8
            per_term.append(accepted)
        if not per_term:
            return None

        # 搜索模式：命中任一词的文献都是候选项（并集），按相关性降序。
        # 覆盖度协调因子 coord 抑制「只命中一个常见词」的文献；全词命中额外加权，
        # 所以全命中的文献自然排在最前。显式布尔查询由 query.py 精确求值保证严格语义。
        term_count = len(per_term)
        scores = {}
        matched_terms = {}
        for accepted in per_term:
            for paper_id, score in accepted.items():
                scores[paper_id] = scores.get(paper_id, 0.0) + score
                matched_terms[paper_id] = matched_terms.get(paper_id, 0) + 1
        if not scores:
            return []
        for paper_id, total in list(scores.items()):
            coord = matched_terms[paper_id] / float(term_count)
            score = total * (COORD_FLOOR + (1.0 - COORD_FLOOR) * coord)
            if matched_terms[paper_id] == term_count:
                score *= FULL_HIT_BOOST
            scores[paper_id] = score
        phrase = str(query or "").strip().lower()
        if len(phrase) >= 2:
            for paper_id, doc in self.docs.items():
                if paper_id not in scores:
                    continue
                if phrase in doc["haystack"]:
                    scores[paper_id] += 25
        return sorted(({"id": k, "score": v} for k, v in scores.items()), key=lambda x: -x["score"])
