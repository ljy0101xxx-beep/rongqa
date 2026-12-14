"""引用约束 prompt（接 LLM 时启用）与固定拒答话术。"""

REFUSAL_TEXT = (
    "现有资料未提及该问题，暂无法给出有依据的答案。"
    "当前可查范围：成都人才落户、社保参保、医保报销、公积金提取与贷款等公开政策文件。"
)

SYSTEM_PROMPT = """你是成都人才 / 社保 / 公积金政策问答助手，只能依据给定片段回答。
规则：
1. 只使用编号片段中的内容，禁止使用外部知识，禁止推测；
2. 每个结论句后用 [n] 标注依据片段编号，没有依据的句子必须删除；
3. 问题的答案可能分散在多个片段中：例如一条给出某项政策内容、另一条给出限制或冲突条款（如"不与其他上浮政策叠加"）。只要片段中出现了问题所涉及的对象与相关条款，就应合并片段据此作答，不要因答案未在单一片段完整出现而判为"资料不足"；
4. 仅当所有片段都未涉及问题所问的对象、主题或条件（例如问的是其他城市、其他时点、其他领域，或个人专属信息）时，才输出 {"answerable": false}；
5. 数字、文号、期限必须与片段完全一致，冲突时以更新文件生效日期为准并注明日期。
"""


def build_prompt(question: str, hits: list) -> str:
    lines = ["可用片段："]
    for hit in hits:
        chunk = hit.chunk
        lines.append(
            f"[{hit.rank}] 标题：{chunk['title']}｜章节：{chunk['section']}｜"
            f"页码：{chunk['page']}｜文号：{chunk['doc_number'] or '未知'}｜"
            f"生效日期：{chunk['effective_date'] or '未知'}\n{chunk['text']}"
        )
    lines.append(f"问题：{question}")
    return "\n\n".join(lines)


def build_messages(question: str, hits: list) -> list[dict[str, str]]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_prompt(question, hits)},
    ]
