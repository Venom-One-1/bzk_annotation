开发一个网页版的标注工具。

## 项目背景
协和医院提供给我们的样本标签，只是到了患者这一级，但很多病不是双眼发病，因此，需要再标注到眼这一级别。这个工具就是为了方便大夫进行确认性标注，也方便我们自己观察实验数据而开发。
![](/home/sqw/Projects/bzk_annotation/imgs/annotation_interface.png)

## 网页版逐眼标注程序开发路线图

首版任务范围为 QiJie 工作簿中的 138 条患者－疾病任务。同一患者跨日和日期不明的影像合并为一次检查。136 条任务展示双眼，`patient_260` 和 `patient_310` 仅展示右眼，共 274 只眼需要医生审核。117 条任务的所有展示位置均有图，另有 21 条保留缺图提示，全部进入审核队列。

| 展示位置 | 取图规则 | 本批核对结果 |
|---|---|---|
| 上排 | 展示同眼彩照（CFP）或 SLO，两者都缺时提示“缺少彩照或 SLO” | 252 眼有图，17 条任务的 22 眼缺图 |
| 下排 | 优先展示同眼独立 OCT 中间帧，缺少时展示同眼 OCTA 的结构 B 扫描中间帧，并标明来源 | 232 眼使用独立 OCT，37 眼使用 OCTA 结构帧，4 条任务的 5 眼提示“缺少 OCT 及 OCTA 结构 B 扫描” |

### 第一阶段　建立任务与逐眼影像清单（已完成）

以本批患者编号和患者级目标疾病建立任务，保留左右眼各自的 QiJie 初标、备注及工作簿行号。用本批各患者的 `metadata/acquisitions.csv` 定位影像，同眼的多次采集保留为可切换的候选。每张候选记录眼别、模态、路径和已知拍摄日期，每个结构扫描记录代表帧及其原始帧号。

通过编号对应表，按最终数据集、最终编号和眼别关联两批合并的 MetaData，核对各眼的模态与数量。计数存在差异时回查批内采集记录及原始目录。例如 `patient_182` 和 `patient_300` 映射到同一最终编号，任务清单仍保留两条原始任务。验收时，138 条任务的每个展示位置都应能追溯到实际文件或相应的缺图说明。

- [任务清单](./data/BZK260824/tasks.json) 中，每条任务包含稳定的 `task_id`、本批编号、目标疾病和 OD/OS 两条来源记录。`merged_metadata` 保存合并表计数，`differing_count_fields` 列出与本批计数有差异的字段。
- [逐眼影像清单](./data/BZK260824/eye_images.json) 通过 `task_id` 和 `eye` 关联任务。276 条来源眼记录中有 274 条 `visible=true`。`batch_counts` 记录本批各模态的文件或扫描数量，扫描组数含仅有定量 CSV 的采集。用顶层 `image_root` 拼接候选的 `path` 即可读取源文件。
- 上、下排分别对应 `top`、`bottom`。`available` 表示可用，从 `candidates[default_index]` 取默认图。`missing` 表示展示缺图说明。`hidden` 表示该眼完全无图。日期不明时 `capture_date` 为 `null`。
- 同眼有多张上排图时默认先选 CFP，再选 SLO。下排先按独立 OCT、OCTA 排序，同类优先展示多帧及常规辐射扫描或黄斑 OCTA。其余候选按已知日期优先、日期和路径升序排列。每组扫描取最接近原始序列中点的已导出结构帧，等距时取较小帧号。
- [生成脚本](./scripts/build_manifest.py) 在项目根目录运行。使用 Linux、Python 3.9 或以上版本及 `openpyxl`。默认读取下列数据路径，可用 `--batch-root` 和 `--output-dir` 指定其他位置。`tasks.json` 中的 `image_manifest_sha256` 可用于检查两份清单是否匹配。

```bash
python scripts/build_manifest.py
```

### 第二阶段　实现双眼阅片界面

左侧显示任务列表，中列为右眼 OD，右列为左眼 OS。每眼影像上方显示目标疾病和标注控件，支持放大查看及切换同眼候选影像，下排注明“独立 OCT”或“OCTA 结构 B 扫描”。用以下病例验收。

| 病例 | 页面应呈现的结果 |
|---|---|
| `patient_305` | 双眼上排提示缺少彩照或 SLO，下排均显示同眼 OCTA 结构 B 扫描 |
| `patient_245` | 双眼上排有图，下排均提示缺少 OCT 及 OCTA 结构 B 扫描 |
| `patient_260` | 仅显示右眼影像和右眼标注控件，右眼上下排齐全 |

### 第三阶段　实现医生标注、自动保存与审核流转

每只展示眼独立选择“目标病阳性”“目标病阴性”或“其他”。选择“其他”必须填写说明，可填“未见异常”或具体病种。QiJie 初标与医生结论分别保存，医生结论初始留空。

选择结果和编辑说明时自动保存草稿，刷新或切换任务后可恢复。所有展示眼均有明确选择，且“其他”的说明已填妥时，才启用“审核完成”。单眼任务只校验展示眼。某个位置缺图时保留提示，医生可根据该眼已有影像完成标注。完成操作保存成功后，更新任务列表并进入下一条待标注任务。

### 第四阶段　试标、回看与导出

用双眼齐全、OCTA 替代、部分缺图和单眼展示的病例试标，核对阅片所见、恢复的草稿及最终导出结果。研究端支持按目标疾病、审核状态和逐眼结论筛选，并可返回原任务回看。

按眼导出本批患者编号、目标疾病、眼别、QiJie 初标、医生结论、“其他”说明、审核状态和影像来源。完全无图的一眼保留“无影像、未参与审核”状态，便于研究人员区分缺失数据与医生确认的阴性。

## 整体数据路径
/data4/lhy/dataset/BeiZiKeData

## 两批原始数据路径  
/data4/lhy/dataset/BeiZiKeData/BeiZiKe260807/0_RawData
/data4/lhy/dataset/BeiZiKeData/BZK260824/0_RawData  

## QiJie 标注的逐眼数据
Projects/bzk_annotation/docs/BZK260824_qijie逐眼标注.xlsx
BZK260824_qijie逐眼标注.xlsx 中 patient_id 对应图片的路径: /data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/
  
## 数据暂时清理的结果
/data4/lhy/dataset/BeiZiKeData/CleanedData

## 北自科数据清洗Pipeline
Projects/bzk_annotation/docs/北自科数据清洗Pipeline.md

## 项目整体概览
Projects/bzk_annotation/docs/北自科260816开会记录.md

## 北自科数据清洗-第一批数据 统计结果
Projects/bzk_annotation/docs/北自科数据清洗-第一批数据.xlsx

## 北自科数据清洗-第二批数据 统计结果
Projects/bzk_annotation/docs/北自科数据清洗-第二批数据.xlsx

## 两批北自科数据合并的 MetaData
Projects/bzk_annotation/docs/北自科数据集MetaData.xlsx






