"""Workspace CSV inspection, deterministic aggregates and evidence replay."""
import csv
import hashlib
import io
import json
import re
import sys
import tempfile
from decimal import Decimal, getcontext
from pathlib import Path

VERSION = json.loads((Path(__file__).resolve().parents[1] / "manifest.json").read_text("utf-8"))["version"]
getcontext().prec = 50


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8")


def workspace_path(name):
    path = Path.cwd().resolve()
    for part in name.split("/"):
        if not part or part.startswith(".") or ":" in part or "\\" in part or part.endswith((" ", ".")):
            raise ValueError("请使用工作区内的相对路径。")
        path /= part
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("路径中不能包含链接。")
    return path


def read_file(name):
    path = workspace_path(name)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"文件不存在或不是独立普通文件：{name}")
    with path.open("rb") as stream:
        data = stream.read(4 * 1024 * 1024 + 1)
    if len(data) > 4 * 1024 * 1024:
        raise ValueError("文件超过 4 MiB。")
    return data


def load_table(name):
    if not name.lower().endswith(".csv"):
        raise ValueError("仅支持 CSV。")
    data = read_file(name)
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    if not 1 <= len(header) <= 100 or len(set(header)) != len(header) or any(
            not col.strip() or len(col) > 128 for col in header):
        raise ValueError("需要 1 至 100 个非空且不重复的列名，列名最长 128 字符。")
    rows = []
    for row in reader:
        if not row:
            continue
        if len(row) != len(header) or len(rows) >= 50000:
            raise ValueError(f"第 {reader.line_num} 行列数不符或超过 50000 条记录。")
        rows.append(row)
    return digest(data), header, rows


def aggregate(query, header, rows):
    op = query["operation"]
    if op not in ("count", "sum", "avg", "min", "max") or ("column" in query) != (op != "count"):
        raise ValueError("count 统计行数，其余统计必须指定数值列 column。")
    metric = header.index(query["column"]) if op != "count" else None
    group = header.index(query["groupBy"]) if "groupBy" in query else None
    filters = {}
    for item in query.get("filters", []):
        index = header.index(item["column"])
        if index in filters:
            raise ValueError("同一列只允许一个等值条件。")
        filters[index] = item["value"]
    groups = {} if group is not None else {"": []}
    for row in rows:
        if any(row[i] != value for i, value in filters.items()):
            continue
        key = row[group] if group is not None else ""
        if len(key) > 256 or (key not in groups and len(groups) >= 200):
            raise ValueError("最多支持 200 个分组，组名最长 256 字符。")
        groups.setdefault(key, []).append(row[metric] if metric is not None else "")
    result = []
    for key, cells in sorted(groups.items()):
        value = valid = len(cells)
        if metric is not None:
            numbers = []
            for cell in cells:
                if not cell:
                    continue
                if not re.fullmatch(r"[+-]?[0-9]{1,28}(?:\.[0-9]{1,9})?", cell):
                    raise ValueError("数值列包含无效值，最多支持 28 位整数及 9 位小数。")
                numbers.append(Decimal(cell))
            valid = len(numbers)
            value = None
            if valid:
                amount = sum(numbers) / valid if op == "avg" else {"sum": sum, "min": min, "max": max}[op](numbers)
                value = format(amount, "f")
        result.append({"group": key if group is not None else None, "rows": len(cells), "valid": valid, "value": value})
    return result


def artifacts(query, source_hash, result):
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(["group", "rows", "valid", "value"])
    for row in result:
        label = row["group"] or ""
        if label.lstrip().startswith(("=", "+", "-", "@")):
            label = "'" + label
        writer.writerow([label, row["rows"], row["valid"], row["value"]])
    table = output.getvalue().encode("utf-8-sig")
    matched = sum(row["rows"] for row in result)
    evidence = {"moduleVersion": VERSION, "query": query, "sourceSha256": source_hash,
                "matchedRows": matched, "resultSha256": digest(table)}
    evidence_id = "ev_" + digest(encode(evidence))
    evidence["evidenceId"] = evidence_id
    report = f"# CSV 统计报告\n\n匹配 {matched} 行。数值统计排除空单元格。\n\n证据 ID `{evidence_id}`\n\n"
    report += "## 查询条件\n\n    " + json.dumps(query, ensure_ascii=False, sort_keys=True) + "\n\n"
    report += "## 结果\n\n| 分组 | 匹配行 | 有效行 | 统计值 |\n|---|---:|---:|---:|\n"
    for row in result:
        label = "全部" if row["group"] is None else (row["group"] or "（空）")
        label = re.sub(r"([^\w ])", r"\\\1", label.replace("\r", " ").replace("\n", " "))
        value = row["value"] if row["value"] is not None else "无有效值"
        report += f"| {label} | {row['rows']} | {row['valid']} | {value} |\n"
    return evidence, {"evidence.json": encode(evidence), "result.csv": table, "report.md": report.encode("utf-8")}


def run(action, params):
    if action not in ("inspect_table", "analyze_table", "verify_evidence"):
        raise ValueError("未知操作。")
    verifying = action == "verify_evidence"
    if verifying:
        expected = params["evidenceId"]
        if not re.fullmatch(r"ev_[a-f0-9]{64}", expected):
            raise ValueError("证据 ID 格式错误。")
        saved = json.loads(read_file(f"analysis/{expected}/evidence.json"))
        if saved.pop("evidenceId") != expected or "ev_" + digest(encode(saved)) != expected:
            raise ValueError("证据记录与 ID 不符。")
        if saved["moduleVersion"] != VERSION:
            raise ValueError("请使用生成证据时的模块版本复算。")
        params = saved["query"]
    source_hash, header, rows = load_table(params["file"])
    if action == "inspect_table":
        return {"sourceSha256": source_hash, "rows": len(rows),
                "missing": {name: sum(row[i] == "" for row in rows) for i, name in enumerate(header)},
                "sample": [[cell[:80] for cell in row] for row in rows[:3]]}
    if verifying and source_hash != saved["sourceSha256"]:
        raise ValueError("来源文件已变化，请重新分析。")
    result = aggregate(params, header, rows)
    evidence, files = artifacts(params, source_hash, result)
    evidence_id = evidence["evidenceId"]
    if verifying and expected != evidence_id:
        raise ValueError("复算结果与原证据不符。")
    directory = f"analysis/{evidence_id}"
    target = workspace_path(directory)
    if verifying or target.exists():
        for name, content in files.items():
            if read_file(f"{directory}/{name}") != content:
                raise ValueError(f"{name} 与复算结果不符。")
    else:
        target.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            for name, content in files.items():
                (Path(staging) / name).write_bytes(content)
            Path(staging).rename(target)
    return {**evidence, "verified": verifying, "directory": directory, "groups": len(result), "preview": result[:20]}


if __name__ == "__main__":
    try:
        print(json.dumps(run(sys.argv[1], json.loads(sys.argv[2])), ensure_ascii=True))
    except (ValueError, KeyError, TypeError, OSError, csv.Error) as error:
        sys.exit(str(error))
