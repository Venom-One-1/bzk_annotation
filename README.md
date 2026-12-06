开发一个网页版的标注工具。

## 项目背景
协和医院提供给我们的样本标签，只是到了患者这一级，但很多病不是双眼发病，因此，需要再标注到眼这一级别。这个工具就是为了方便大夫进行确认性标注，也方便我们自己观察实验数据而开发。
[双眼阅片界面效果图](./imgs/annotation_interface.png)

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

### 第二阶段　实现双眼阅片界面（已完成）

#### 启动和查看

在项目根目录运行 Uvicorn。同一台服务器上已经验证过的 Python 环境可直接启动服务。

```bash
cd /home/sqw/Projects/bzk_annotation
/data4/lhy/dataset/BeiZiKeData/BZK260824/4_ManualLabel/FrameWorkCode/.venv/bin/python -m uvicorn review_app:app --host 127.0.0.1 --port 8765
```

浏览器打开[双眼阅片界面](http://127.0.0.1:8765/)。在个人电脑上访问远程服务器时，先用平时的 SSH 登录地址建立本地端口转发，例如 `ssh -N -L 8765:127.0.0.1:8765 sqw@服务器地址`，然后在电脑浏览器打开同一网址。通过 `?patient=patient_305` 等查询参数可直接定位病例。前台运行的服务用 Ctrl+C 停止。

在新的 Python 3.10+ 虚拟环境中，先运行 `python -m pip install -r requirements-reader.txt`，随后使用该环境的 `python -m uvicorn review_app:app --host 127.0.0.1 --port 8765`。服务需能读取清单和其中 `image_root` 所指的影像目录。默认清单目录是 `data/BZK260824/`，可用 `BZK_MANIFEST_DIR` 指定。医生草稿和已完成的结论保存在 `.local/reviews.sqlite3`，可用 `BZK_REVIEW_DB` 指定其他数据库路径。

#### 界面与操作

阅片 Web 应用通过 Uvicorn 运行 Python ASGI 服务。左侧任务列表和右侧导航参考[示例一（列表与导航）](./imgs/example_interface_1.jpg)和[示例二（状态筛选）](./imgs/example_interface_2.jpg)。

- **任务列表**每行对应一条患者－疾病任务，依次显示序号、本批 `patient_id`、标注状态。点击行可打开任务，当前行高亮。筛选后保留该任务在完整列表中的序号，便于定位同一条任务。
- **标注状态**反映医生的审核进度。尚未填写医生结论为“未标注”，已有标注草稿且尚未完成审核为“标注中”，点击“审核完成”并成功保存后为“已标注”。打开任务查看影像或切换同眼候选图时，保留原状态。
- **状态筛选**位于列表上方，标签为“按标注状态筛选”。默认选项“全部状态”显示所有任务，也可选择“未标注”“标注中”或“已标注”，只查看对应任务。下拉框下方分别显示三种状态的任务总数。
- **任务导航**位于右侧阅片区顶部。“上一任务”和“下一任务”按当前筛选列表的顺序切换患者－疾病任务，联动更新选中行和阅片内容。到达首条或末条时，禁用对应方向的按钮。

阅片区中列为右眼 OD，右列为左眼 OS。每眼影像上方显示目标疾病和标注控件，支持放大查看及切换同眼候选影像，下排注明“独立 OCT”或“OCTA 结构 B 扫描”。

**QiJie 标注参考**与影像、医生标注控件在同一阅片页面上显示。字段取自[QiJie 逐眼标注工作簿](./docs/BZK260824_qijie逐眼标注.xlsx)。

每个展示眼的只读参考区顶部常显以下提示，备注为空或按规则隐藏时也保留提示。

> 以下初标和备注由魏奇杰提供，并非金标准，仅供医生参考。

| 工作簿字段 | 界面位置与显示内容 |
|---|---|
| 患者级标签 | 在右侧阅片区顶部的患者编号旁显示本任务的患者级标签（`target_disease`）。 |
| 眼别 | 在每个展示眼的列标题中写明“右眼（OD）”或“左眼（OS）”。 |
| qijie眼别级标注 | 在对应眼的列标题下设置只读的“QiJie 参考”区，显示该眼的初标原文（`qijie_label`）。医生在独立控件中填写本次结论。 |
| qijie备注 | 在同眼初标下方显示该眼的备注（`qijie_note`）。显示时略去“激光术后”及随之多余的分隔符，其余内容保留原文。过滤后为空与原备注为空时均省略备注行。 |

切换任务时，参考信息随患者和眼别一起更新。备注过滤仅作用于界面展示，原始工作簿和任务清单保留完整备注，便于回溯。

用以下病例验收。

| 病例 | 页面应呈现的结果 |
|---|---|
| `patient_305` | 双眼上排提示缺少彩照或 SLO，下排均显示同眼 OCTA 结构 B 扫描 |
| `patient_245` | 双眼上排有图，下排均提示缺少 OCT 及 OCTA 结构 B 扫描 |
| `patient_260` | 仅显示右眼影像和右眼标注控件，右眼上下排齐全 |
| `patient_176` | 右眼备注仅有“激光术后”，省略该眼备注行，仍显示右眼初标 |
| `patient_187` | 左眼备注“激光术后，前膜”仅显示“前膜” |
| `patient_206` | 左眼备注显示“PM?”，右眼显示“PM”，保留原有问号 |

以上 6 个病例已通过 Chromium 浏览器验收，同时验证了状态筛选、原序号导航、候选切换、原图放大和草稿恢复。要复跑[浏览器验收](./tests/test_reader.py)，在服务的 Python 环境中安装 Playwright 和 Chromium，然后运行下列命令。测试自动启动临时端口并使用独立数据库。

```bash
python -m pip install playwright
python -m playwright install chromium
python tests/test_reader.py
```

如果本机已有 Chromium，可通过环境变量 `BZK_TEST_CHROMIUM` 指定其可执行文件路径。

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






