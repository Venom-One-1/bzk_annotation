# 北自科数据与文件路径

## 两批原始数据路径与清理结果

| 用途 | 服务器路径 |
|---|---|
| 整体数据路径 | `/data4/lhy/dataset/BeiZiKeData` |
| 第一批原始数据 | `/data4/lhy/dataset/BeiZiKeData/BeiZiKe260807/0_RawData` |
| 第二批原始数据 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/0_RawData` |
| 数据清理结果 | `/data4/lhy/dataset/BeiZiKeData/CleanedData` |
| 第一批眼底影像 | `/data4/lhy/dataset/BeiZiKeData/BeiZiKe260807/3_UseableData/眼底/` |
| 第二批眼底影像（QiJie 标注对应目录） | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/` |

## 标注、清洗与统计文件

项目根目录为 `/home/sqw/Projects/bzk_annotation`。以 `./` 开头的路径均相对于此目录。

| 用途 | 项目文件 |
|---|---|
| QiJie 标注的逐眼数据 | [`./docs/BZK260824_qijie逐眼标注.xlsx`](./docs/BZK260824_qijie逐眼标注.xlsx) |
| 两批合并的 MetaData | [`./docs/北自科数据集MetaData.xlsx`](./docs/北自科数据集MetaData.xlsx) |
| 第一批数据清洗统计 | [`./docs/北自科数据清洗-第一批数据.xlsx`](./docs/北自科数据清洗-第一批数据.xlsx) |
| 第二批数据清洗统计 | [`./docs/北自科数据清洗-第二批数据.xlsx`](./docs/北自科数据清洗-第二批数据.xlsx) |
| 数据清洗流程 | [`./docs/北自科数据清洗Pipeline.md`](./docs/北自科数据清洗Pipeline.md) |
| 项目整体概览 | [`./docs/北自科260816开会记录.md`](./docs/北自科260816开会记录.md) |

**从 QiJie 工作簿查影像**　将表中的 `patient_id` 接在第二批眼底影像目录后，即可定位患者文件夹。该文件夹下的 `metadata/acquisitions.csv` 记录各次采集。

## 眼别名单与患者编号

| 用途 | 服务器路径 |
|---|---|
| 待医生标注眼别名单 | [`/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批数据需标注眼别级标签眼底组患者List/待医生标注眼别名单.csv`](/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批数据需标注眼别级标签眼底组患者List/待医生标注眼别名单.csv) |
| 两批重复患者对照 | [`/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批重复患者记录_261207/前两批数据重复患者列表.xlsx`](/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批重复患者记录_261207/前两批数据重复患者列表.xlsx) |
| QiJie 编号与清洗后编号对应表 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/4_ManualLabel/exports/BZK260824_qijie编号与CleanedData对应.xlsx` |
| 患者与原始影像依据 | `/data4/lhy/dataset/BeiZiKeData/RawDataLable/前两批数据需标注眼别级标签眼底组患者List/核对记录/患者与原始影像依据.json` |
| 清洗过程索引 | `/data4/lhy/dataset/BeiZiKeData/CleanedData/ProcessProgress.sqlite` |

## 标注程序使用的清单与记录

| 用途 | 路径 |
|---|---|
| 前两批完整范围清单 | [`./data/complete/roster.json`](./data/complete/roster.json) |
| 第二批基线任务清单 | [`./data/BZK260824/tasks.json`](./data/BZK260824/tasks.json) |
| 第二批基线逐眼影像清单 | [`./data/BZK260824/eye_images.json`](./data/BZK260824/eye_images.json) |
| 英文病种推荐词表 | [`./docs/concepts.linyan59.en.txt`](./docs/concepts.linyan59.en.txt) |
| 原入口 10089 的个人草稿和已审核结果（默认数据库） | `./.local/reviews.sqlite3` |
| 新入口 10091 的个人草稿和已审核结果 | `./.local/initial-reviews.sqlite3` |
| 公网接入服务联调库（独立测试进度） | `./.local/public-test/reviews.sqlite3` |
| 公网接入配置与运维 | [本机服务](./deploy/bzk-reader-public.service)、[隧道服务](./deploy/bzk-tunnel.service)、[连接参数示例](./deploy/bzk-tunnel.env.example)、[联调与回退](./deploy/public-entry.md) |
| 新入口使用的 xirong 图像质量复核版（只读副本） | `~/.config/bzk-reader/initial/xirong-20261225.sqlite3` |
| 复核版原始备份 | `./.local/backups/xirong-20261225-000311-quality-confirmed/` |
| 前两批逐眼核查报告 | [`./docs/annotation_scope_exam.html`](./docs/annotation_scope_exam.html) |
| 双标签患者清单 | [`./docs/patients_with_two_labels.html`](./docs/patients_with_two_labels.html) |
| 第二批扩围前标注范围 | [`./docs/BZK260824-annotation-scope.md`](./docs/BZK260824-annotation-scope.md) |

**从清单查原图**　将影像的 `path` 接在同一份清单的 `image_root` 后。两份清单使用不同的根目录。

| 清单 | `image_root` |
|---|---|
| `roster.json` | `/data4/lhy/dataset/BeiZiKeData` |
| `eye_images.json` | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData` |

### patient_027 彩照示例

| 来源 | 目录或文件（相对 `roster.json` 的 `image_root`） |
|---|---|
| 界面保留的右眼 CFP | `BeiZiKe260807/3_UseableData/眼底/patient_027/CFP/patient_027_20251030_142527_Non_myd_R_001.jpg` |
| 界面保留的左眼 CFP | `BeiZiKe260807/3_UseableData/眼底/patient_027/CFP/patient_027_20251030_142527_Non_myd_L_001.jpg` |
| 已隐藏的重复 CFP 所在目录 | `BZK260824/3_UseableData/眼底/patient_290/CFP/` |

### 右眼 OCT 人工复核路径

以下为第二批原图的绝对路径。[代表帧选取规则](./README.md#patient_231-右眼-oct-代表帧)仅涉及 `patient_231` 右眼。

| 患者与眼别 | 用途 | 原图路径 |
|---|---|---|
| `patient_231` OD | 采用第 7 帧 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描/OCT_f0007.png` |
| `patient_231` OD | 原第 9 帧，供复核对照 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/patient_231/OCT/20260413_163946_右眼_12.00mm_辐射扫描/OCT_f0009.png` |
| `patient_258` OD | 保留第 9 帧 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/patient_258/OCT/20260526_101541_右眼_12.00mm_辐射扫描/OCT_f0009.png` |
| `patient_259` OD | 保留第 9 帧 | `/data4/lhy/dataset/BeiZiKeData/BZK260824/3_UseableData/眼底/patient_259/OCT/20260602_103643_右眼_12.00mm_辐射扫描/OCT_f0009.png` |

## 脚本、服务与界面参考

| 用途 | 路径或入口 |
|---|---|
| 清单生成 | [`./scripts/build_complete_scope.py`](./scripts/build_complete_scope.py)（前两批）、[`./scripts/build_manifest.py`](./scripts/build_manifest.py)（第二批基线） |
| 验收测试 | [`./tests/test_reader.py`](./tests/test_reader.py)、[`./tests/test_review_store.py`](./tests/test_review_store.py) |
| 服务依赖 | [`./requirements-reader.txt`](./requirements-reader.txt) |
| 服务器 Python | `/data4/lhy/dataset/BeiZiKeData/BZK260824/4_ManualLabel/FrameWorkCode/.venv/bin/python` |
| 校园网服务与配置目录 | [`./deploy/bzk-reader-campus.service`](./deploy/bzk-reader-campus.service)、[`./deploy/bzk-reader-initial.service`](./deploy/bzk-reader-initial.service)、`~/.config/bzk-reader/` |
| 公开证书与签发脚本 | [`./docs/BZK-reader-126.cer`](./docs/BZK-reader-126.cer)、[`./scripts/campus_tls.py`](./scripts/campus_tls.py) |
| 预填草稿入口 | [校园网标注页](https://10.77.110.126:10091/) · [标注结果页](https://10.77.110.126:10091/research) |
| 原入口及本机开发 | [校园网标注页](https://10.77.110.126:10089/) · [标注结果页](https://10.77.110.126:10089/research) · [本机开发页](http://127.0.0.1:8765/) |
| 界面参考图 | [双眼阅片效果图](./imgs/annotation_interface.png) · [列表与导航](./imgs/example_interface_1.jpg) · [状态筛选](./imgs/example_interface_2.jpg) |
| 历史截图 | [图像质量与选图](./imgs/interface_1.png) · [患者编号](./imgs/interface_2.png) · [任务排序](./imgs/interface_3.png) |
