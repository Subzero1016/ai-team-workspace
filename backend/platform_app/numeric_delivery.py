"""Render a verified addition as a scalar when the task explicitly asks for one."""

import re
from collections import Counter
from fractions import Fraction

# Recognize an affirmative, final output clause, without treating requests for equations or units as scalar requests.
SCALAR_CLAUSE = re.compile(
    r"(?:^|[，,。；;：:\n]|然后|最后|并且|并)\s*(?:请)?(?:只|仅)(?:需)?(?:输出|返回|回答|给出)\s*"
    r"(?:(?:(?:它们|两者|二者|两数|两个值|这两个值)(?:之|的)?)?(?:和|总和|合计|总数)|"
    r"(?:一个|最终|合计|最终的)?(?:数字|数值))\s*[。.!！]?\s*$"
)
NUMBER = r"[+-]?[0-9]{1,64}(?:\.[0-9]{1,64})?"
SUM_EQUATION = re.compile(rf"({NUMBER}(?:\s*[+＋]\s*{NUMBER})+)\s*[=＝]\s*({NUMBER})")


def scalar_readings(run):
    steps = run.data.get("steps", [])
    if not steps:
        return ()
    # A later steering instruction may change what the user wants delivered.
    instruction = (run.data.get("guidance") or [run.data["instruction"]])[-1]
    if not SCALAR_CLAUSE.search(instruction):
        return ()
    values = [str(s["result"]).strip() for s in steps if s.get("tool") and "result" in s]
    if len(values) < 2 or not all(re.fullmatch(NUMBER, v) for v in values):
        return ()
    return tuple(map(Fraction, values))


def render_sum(answer, readings):
    equation = SUM_EQUATION.fullmatch(answer)
    if equation:
        # The full-match above establishes the operators before reading the signed operands.
        terms = re.findall(NUMBER, equation[1])
        if Counter(map(Fraction, terms)) == Counter(readings) and sum(readings) == Fraction(equation[2]):
            return equation[2]
    return answer


def receipt_delivery(instruction, steps, answer):
    """Honor an explicit scalar read/sum contract using the committed tool outputs."""
    from decimal import Decimal, localcontext

    clauses = re.split(r"[，,。；;：:\n]", instruction.strip().rstrip("。.!！"))
    last = clauses[-1].strip()
    identifier = re.search(r"(?:只|仅)(?:回答|输出|返回)(?:其|该)?(?:编号|代号|标识符|ID)$", last, re.I)
    if identifier:
        labeled = re.fullmatch(
            r"\s*(?:读取|查得|获得)?(?:档案|任务|记录|订单)?(?:编号|代号|标识符|ID)"
            r"\s*(?:为|是)?\s*[:：]?\s*([a-zA-Z0-9][a-zA-Z0-9._/-]{0,95})\s*[。]?\s*",
            answer,
            re.I,
        )
        return labeled[1] if labeled else answer
    bare_read = re.fullmatch(
        r"(?:最后)?(?:请)?(?:只|仅)(?:回答|输出|返回)(?:成功)?(?:读取|读)(?:到)?的(?:数字|数值)", last
    )
    bare_sum = re.fullmatch(
        r"(?:最后)?(?:请)?(?:只|仅)(?:回答|输出|返回)(?:这)?两个(?:读取)?结果的(?:和|总和)", last
    )
    if not (bare_read or bare_sum):
        return answer
    results = [item for item in steps if "tool" in item and "result" in item]
    if not results or any(not re.fullmatch(NUMBER, str(item["result"]).strip()) for item in results):
        return answer
    if bare_read and len(results) == 1:
        return str(results[0]["result"]).strip()
    if bare_sum and len(results) == 2 and len({item.get("resource") for item in results}) == 2:
        values = [Decimal(str(item["result"]).strip()) for item in results]
        with localcontext() as ctx:
            ctx.prec = sum(len(x.as_tuple().digits) + abs(x.as_tuple().exponent) for x in values) + 1
            return format(sum(values), "f")
    return answer


def handoff_identifier(instruction, answer, handoff):
    """A bare identifier can be projected only from the verified recipient's delivery."""
    if not re.search(
        r"(?:只|仅)(?:回答|输出|返回)(?:其|该)?(?:编号|代号|标识符|ID)[。.!！]?\s*$", instruction, re.I
    ):
        return answer
    pattern = r"(?<![A-Za-z0-9._/-])(?=[A-Za-z0-9._/-]*[A-Za-z])(?=[A-Za-z0-9._/-]*\d)[A-Za-z0-9][A-Za-z0-9_/-]{0,95}(?![A-Za-z0-9_/-])"
    identifiers = set(re.findall(pattern, handoff))
    if len(identifiers) == 1 and identifiers == set(re.findall(pattern, answer)):
        return identifiers.pop()
    return answer
