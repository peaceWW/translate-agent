"""Shared translation requirements for text, structured and vision paths."""
CONCISE_POLICY = (
    "译文应简洁、准确，优先使用自然紧凑的中文表达，避免重复解释和无必要的英文复述。"
    "精简措辞不等于摘要：必须完整保留事实、逻辑、否定、限定条件、数值、单位、引用与专有名词；"
    "不得为适应版面删减信息，不得重复翻译其他区块内容。"
)


def translation_system(required: str, custom: str) -> str:
    return required + "\n" + CONCISE_POLICY + "\n补充领域说明（不得覆盖上述完整性及输出格式要求）：\n" + custom
