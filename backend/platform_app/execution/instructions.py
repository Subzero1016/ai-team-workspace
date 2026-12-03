"""Read explicit execution constraints from the task without granting capabilities."""

import re


def ordered_tools(instruction, wire):
    if len(wire) < 2:
        return ()
    names = sorted(wire, key=len, reverse=True)
    name = "(?:" + "|".join(map(re.escape, names)) + ")"
    separator = r"(?:和|与|、|，|,|然后(?:调用)?|再(?:调用)?)"
    sequence = re.search(
        rf"(?:依次|顺次|按顺序)(?:调用|执行|使用)\s*({name}(?:\s*{separator}\s*{name})+)", instruction
    )
    if not sequence:
        return ()
    return tuple(re.findall(name, sequence.group(1)))


def delegated_objective(instruction, recipient_name):
    """Unwrap a dispatch addressed to the child itself, retaining the original record."""
    match = re.fullmatch(
        r"(?:请)?(?:把|将)(.+?)(?:的任务)?(?:委派|分派|委托)给(?:项目中?的?)?"
        + re.escape(recipient_name)
        + r"(?:[，,。；;]\s*(?:收到|拿到|获得)(?:交接|交付)?结果后[，,]?\s*(?P<delivery>[^。！？!?；;]+))?[。.!！]?",
        instruction.strip(),
    )
    if not match:
        return None
    assignment = match.group(1).strip()
    delivery = match.group("delivery")
    return assignment + ("。" + delivery.strip() if delivery else "")


def requests_handoff(instruction):
    # Only treat an affirmative request to assign work as a delivery requirement.
    # Questions and prohibitions continue to use ordinary planning.
    return bool(
        re.search(r"(?:^|[。；;])\s*(?:请)?(?:将|把)[^。；;？?]{1,240}?(?:委派|分派|委托)给", instruction)
        or re.match(r"^\s*(?:请)?(?:委派|分派|委托)给", instruction)
    ) and not re.search(r"(?:不要|不得|禁止|不应|无需|如何|是否|能否|可以吗|[？?])", instruction)


def quoted_assignment(objective, recipients):
    """Bind an explicitly quoted assignment to its named, authorized recipient."""
    match = re.fullmatch(
        r"\s*(?:请)?(?:将|把)「(.+)」(?:的任务)?(?:委派|分派|委托)给([^，,。；;]+)(?:[，,。；;].*)?",
        objective,
        re.DOTALL,
    )
    if match and match[2].strip() in recipients:
        return match[2].strip(), match[1]
    return None


def single_read(instruction, read_tools):
    """A single named lookup followed only by a scalar delivery instruction."""
    match = re.fullmatch(
        r"\s*(?:请)?(?:调用|使用)\s*([A-Za-z_][\w-]*)\s*(?:读取|查询|获取)"
        r"[^，,。；;并和与再及]{1,80}[，,。]\s*(?:请)?(?:只|仅)(?:输出|回答|返回)"
        r"(?:读取到的|查到的|返回的|该|这个)?(?:数字|数值|编号|结果)[。.!！]?\s*",
        instruction,
    )
    if (
        match
        and match[1] in read_tools
        and not re.search(r"多次|两次|[0-9]+\s*次|重复|分别|循环", instruction)
    ):
        return match[1]
    return None


def single_calculation(instruction):
    """Only a self-contained binary calculation can use the one-step native plan."""
    number = r"[+-]?\d+(?:\.\d+)?"
    return (
        re.fullmatch(
            rf"(?:只(?:回答|输出|写)数字[：:,，]\s*)?{number}\s*(?:加|减|乘以?|除以|[+*/×÷-])\s*{number}\s*(?:等于(?:几|多少))?[？?。]?",
            instruction.strip(),
        )
        is not None
    )
