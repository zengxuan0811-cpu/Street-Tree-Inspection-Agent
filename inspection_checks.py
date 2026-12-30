"""Convert documented defects and places into actionable inspection instructions."""
import re


DEFECTS = (
    ("根盘", ("根系", "根部", "根盘", "树池开裂", "根颈", "拔根", "倒伏"),
     "查看根颈、根盘有无抬起，记录树池和邻侧地面裂缝。"),
    ("树干", ("树干", "主干", "干裂", "空洞", "树身受损", "树皮剥落"),
     "查看树干损伤部位和裂缝走向，记录是否存在空洞或腐朽。"),
    ("倾斜", ("倾斜", "歪斜", "倒向", "晃动"),
     "对比上次登记的倾斜方向，标记可能影响的行人或车行空间。"),
    ("树冠", ("枯枝", "断枝", "折枝", "裂枝", "挂枝", "枝杈", "主枝", "树冠", "悬枝", "枝条折断"),
     "从地面查看折裂枝、悬枝和主枝连接处，记录对应的树冠方位。"),
    ("支撑", ("支撑", "支架", "绑扎", "拉索", "加固"),
     "查看支撑杆、绑带与接地点有无松脱、磨损或移位。"),
    ("枯衰病损", ("蛀孔", "病斑", "枯衰", "病虫", "腐朽", "衰弱"),
     "记录可见枯衰或病损部位、范围和照片，供养护人员复核。"),
)


def defect_checks(note):
    clauses = [clause for clause in re.split(r"[，。；、\n,;]", str(note or ""))
               if not clause.strip().startswith(("无", "未见", "未发现", "已排除"))]
    return [(part, check) for part, terms, check in DEFECTS
            if any(term in clause for clause in clauses for term in terms)]


def check_at(location, context, default):
    findings = defect_checks(context)
    if findings:
        parts = "、".join(part for part, _ in findings)
        actions = "".join(action for _, action in findings)
        return f"{location}优先复查{parts}。{actions}", parts
    return f"{location}{default}", None
