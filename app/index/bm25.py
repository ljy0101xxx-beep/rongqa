"""BM25 关键词通道：jieba 分词 + 自定义政策词典。"""

import math
from collections import Counter

import jieba

CUSTOM_WORDS = [
    "蓉城人才绿卡",
    "灵活就业",
    "积分落户",
    "人才落户",
    "缴费基数",
    "报销比例",
    "异地就医",
    "公积金",
    "社保",
    "医保",
    "缴存",
    "参保",
    "补贴",
    "职称",
    "档案",
    "应届生",
    "居住证",
    "落户",
]

for _word in CUSTOM_WORDS:
    jieba.add_word(_word)

STOPWORDS = {
    "的",
    "了",
    "和",
    "与",
    "及",
    "在",
    "是",
    "有",
    "为",
    "对",
    "按",
    "并",
    "或",
    "等",
    "中",
    "上",
    "下",
    "个",
    "我",
    "你",
    "他",
    "如何",
    "怎么",
    "什么",
    "需要",
    "可以",
    "能否",
    "多少",
    "钱",
    "最多",
    "最少",
    "能",
    "要",
    "会",
    "吗",
    "呢",
    "吧",
    "请问",
}


# 查询侧同义改写：问题用词与政策正文词形不一致时的最小映射。
# 例：用户问「大专」，正文写「专科」；问「人才落户」，正文写「落户/人才引进」。
# 接入语义向量模型后由向量召回覆盖，届时可移除。
QUERY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "大专": ("专科",),
    "人才落户": ("落户", "人才", "引进"),
    "男女": ("男性", "女性"),
    "年龄": ("周岁",),
}


def expand_query_terms(terms: list[str]) -> list[str]:
    """为查询词追加同义改写形式，返回新列表，不改动原列表。"""
    extra = [form for term in terms for form in QUERY_SYNONYMS.get(term, ())]
    return terms + extra


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for token in jieba.lcut(text):
        token = token.strip()
        if not token or token in STOPWORDS:
            continue
        if len(token) == 1 and not token.isascii():
            continue
        if len(token) == 1 and not token.isalnum():
            continue
        tokens.append(token.lower())
    return tokens


class BM25Index:
    name = "bm25-jieba"

    def __init__(self, k1: float = 1.5, b: float = 0.75) -> None:
        self._k1 = k1
        self._b = b
        self._ids: list[str] = []
        self._term_freqs: list[Counter[str]] = []
        self._lengths: list[int] = []
        self._document_frequency: Counter[str] = Counter()
        self._average_length = 0.0
        self._total = 0

    def build(self, chunks: list[dict]) -> None:
        self._ids = [chunk["chunk_id"] for chunk in chunks]
        self._term_freqs = []
        self._lengths = []
        self._document_frequency = Counter()

        for chunk in chunks:
            tokens = tokenize(chunk["text"])
            frequencies = Counter(tokens)
            self._term_freqs.append(frequencies)
            self._lengths.append(len(tokens))
            self._document_frequency.update(frequencies.keys())

        self._total = len(chunks)
        self._average_length = (
            sum(self._lengths) / len(self._lengths) if self._lengths else 0.0
        )

    def idf(self, term: str) -> float:
        frequency = self._document_frequency.get(term, 0)
        return math.log(1 + (self._total - frequency + 0.5) / (frequency + 0.5))

    def search(self, question: str, top_k: int) -> list[tuple[str, float]]:
        terms = expand_query_terms(tokenize(question))
        if not terms or not self._ids:
            return []

        scored: list[tuple[str, float]] = []
        average_length = self._average_length or 1.0
        for index, frequencies in enumerate(self._term_freqs):
            length = self._lengths[index] or 1
            score = 0.0
            for term in terms:
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                denominator = frequency + self._k1 * (
                    1 - self._b + self._b * length / average_length
                )
                score += self.idf(term) * frequency * (self._k1 + 1) / denominator
            if score > 0:
                scored.append((self._ids[index], round(score, 4)))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]
