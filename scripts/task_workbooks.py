"""Read QiJie's eye-level records and attach counts from the merged dataset."""

from pathlib import Path

from openpyxl import load_workbook


COUNT_COLUMNS = {
    "CFP数": "cfp_count",
    "SLO数": "slo_count",
    "OCT组数": "oct_group_count",
    "OCT-BScan数": "oct_bscan_count",
    "OCTA组数": "octa_group_count",
    "OCTA-BScan数": "octa_bscan_count",
}
EYE_CODES = {"左眼": "OS", "右眼": "OD", "OS": "OS", "OD": "OD"}


def _rows(path, sheet, columns):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet not in book.sheetnames:
            raise ValueError(f"{path} 缺少工作表 {sheet!r}")
        worksheet = book[sheet]
        # The supplied merged workbook declares A1:A1 despite containing 970 data rows.
        worksheet.reset_dimensions()
        rows = worksheet.values
        headers = next(rows, ())
        indices = {}
        for name in columns:
            if headers.count(name) != 1:
                raise ValueError(f"{path} 的 {sheet} 表中应有且仅有一列 {name!r}")
            indices[name] = headers.index(name)
        records = []
        for number, values in enumerate(rows, start=2):
            if all(v is None for v in values):
                continue
            row = {
                name: values[i] if i < len(values) else None
                for name, i in indices.items()
            }
            records.append((number, row))
        return records
    finally:
        book.close()


def _required_text(row, field, source):
    value = row[field]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{source} 的 {field} 应为非空文本")
    return value.strip()


def _eye(row, source):
    eye_name = _required_text(row, "眼别", source)
    if eye_name not in EYE_CODES:
        raise ValueError(f"{source} 包含未知眼别 {eye_name!r}")
    return EYE_CODES[eye_name]


def _source_index(mapping_path):
    result = {}
    columns = ("qijie原患者编号", "眼别", "最终数据集", "最终患者编号")
    for number, row in _rows(mapping_path, "原编号到最终目录", columns):
        source = f"{Path(mapping_path).name} 第 {number} 行"
        eye = _eye(row, source)
        key = (_required_text(row, "qijie原患者编号", source), eye)
        if key in result:
            raise ValueError(f"{source} 重复映射来源眼 {key}")
        result[key] = (
            _required_text(row, "最终数据集", source),
            _required_text(row, "最终患者编号", source),
            eye,
        )
    return result


def _metadata_index(metadata_path, mapped_eyes):
    result = {}
    columns = ("数据集", "患者编号", "眼别", *COUNT_COLUMNS)
    for number, row in _rows(metadata_path, "MetaData", columns):
        source = f"{Path(metadata_path).name} 第 {number} 行"
        dataset = _required_text(row, "数据集", source)
        patient_id = _required_text(row, "患者编号", source)
        # The combined dataset also contains rows for unrelated eyes marked 未知.
        eye = EYE_CODES.get(_required_text(row, "眼别", source))
        key = (dataset, patient_id, eye)
        if key not in mapped_eyes:
            continue
        if key in result:
            raise ValueError(f"{source} 重复记录合并数据眼 {key}")
        reference = {"dataset": dataset, "patient_id": patient_id, "eye": eye}
        for column, field in COUNT_COLUMNS.items():
            count = row[column]
            if type(count) is not int or count < 0:
                raise ValueError(f"{source} 的 {column} 应为非负整数，实际为 {count!r}")
            reference[field] = count
        result[key] = reference
    return result


def load_eye_rows(qijie_path, mapping_path, metadata_path):
    """Return source eye rows in workbook order. Counts refer to the merged dataset."""
    mapping = _source_index(mapping_path)
    metadata = _metadata_index(metadata_path, set(mapping.values()))
    columns = ("患者编号", "患者级标签", "眼别", "qijie眼别级标注", "qijie备注")
    results = []
    seen = set()
    for number, row in _rows(qijie_path, "qijie逐眼标注", columns):
        source = f"{Path(qijie_path).name} 第 {number} 行"
        patient_id = _required_text(row, "患者编号", source)
        eye = _eye(row, source)
        key = (patient_id, eye)
        disease = _required_text(row, "患者级标签", source)
        review_key = (patient_id, disease, eye)
        if review_key in seen:
            raise ValueError(f"{source} 重复记录来源眼 {review_key}")
        seen.add(review_key)
        if key not in mapping:
            raise ValueError(f"{source} 无来源眼 {key} 的编号映射")
        merged_key = mapping[key]
        if merged_key not in metadata:
            raise ValueError(f"{source} 在 MetaData 中无对应的合并数据眼 {merged_key}")
        results.append({
            "patient_id": patient_id,
            "target_disease": disease,
            "eye": eye,
            "qijie_label": row["qijie眼别级标注"] if row["qijie眼别级标注"] is not None else "",
            "qijie_note": row["qijie备注"] if row["qijie备注"] is not None else "",
            "source_row": number,
            "merged_metadata": metadata[merged_key].copy(),
        })
    return results
