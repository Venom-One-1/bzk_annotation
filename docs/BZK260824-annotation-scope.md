# BZK260824 双模态标注范围与逐眼清单（审阅稿）

拟将本批 138 个编号的标注队列调整为 **113 个任务、212 眼**。其中 99 个任务展示双眼，14 个仅展示合格眼，25 个整例排除。本稿列出拟调整的范围，待审阅后实施。

## 判定口径

对同一批内患者编号的右眼（OD）和左眼（OS）分别核对全部影像候选。同一眼须同时具备至少一张彩照（CFP）或 SLO，以及至少一张来源为独立 OCT 的结构 B 扫描。OCTA 结构帧不能补足缺少的独立 OCT。同眼多张图或多次采集只计一眼，采集日期沿用本批已有的合并口径。核对时逐项检查候选文件存在且非空。[任务清单及最终编号映射](../data/BZK260824/tasks.json) · [逐眼影像清单](../data/BZK260824/eye_images.json)

## 数量核对

| 处理方式 | 批内编号数 | 拟展示右眼 | 拟展示左眼 | 拟展示眼数 | 排除眼数 |
|---|---:|---:|---:|---:|---:|
| 保留双眼 | 99 | 99 | 99 | 198 | 0 |
| 仅保留右眼 | 6 | 6 | 0 | 6 | 6 |
| 仅保留左眼 | 8 | 0 | 8 | 8 | 8 |
| 整例排除 | 25 | 0 | 0 | 0 | 50 |
| **合计** | **138** | **105** | **107** | **212** | **64** |

原始 276 条眼别记录中，64 眼（右眼 33、左眼 31）不合格。其中 62 眼在原标注界面可见，另 2 眼是 `patient_260` 和 `patient_310` 原本就无图的左眼。按缺项细分，40 眼有彩照或 SLO 但缺独立 OCT，其中 35 眼有 OCTA 结构帧。另有 20 眼有独立 OCT 但同时缺彩照和 SLO，4 眼两种必需影像均缺（2 眼仅有 OCTA 结构帧，2 眼无图）。

| 合格组合 | 按批内任务计眼 | 按最终患者编号和眼别去重 |
|---|---:|---:|
| 彩照＋独立 OCT | 94 | 92 |
| SLO＋独立 OCT | 118 | 118 |
| **合计** | **212** | **210** |

本批合格眼中，上述两种组合没有重叠。`patient_182` 和 `patient_300` 的双眼均合格，两个批内编号均映射到眼底组最终编号 `patient_182`。标注队列沿用两个原任务，研究统计按最终患者编号及眼别去重后共有 **112 位患者、210 只独立眼**（右眼 104、左眼 106）。

## 单眼保留清单（14 个编号）

| 批内编号 | 拟展示眼别 | 合格影像 | 拟排除眼别 | 排除原因 |
|---|---|---|---|---|
| `patient_180` | 右眼（OD） | SLO＋独立 OCT | 左眼（OS） | 仅有 SLO，缺独立 OCT |
| `patient_188` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_202` | 右眼（OD） | SLO＋独立 OCT | 左眼（OS） | 有独立 OCT，缺彩照和 SLO |
| `patient_208` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_211` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_216` | 左眼（OS） | 彩照＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_246` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_254` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_255` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_256` | 右眼（OD） | SLO＋独立 OCT | 左眼（OS） | 有独立 OCT，缺彩照和 SLO |
| `patient_258` | 左眼（OS） | SLO＋独立 OCT | 右眼（OD） | 有独立 OCT，缺彩照和 SLO |
| `patient_260` | 右眼（OD） | SLO＋独立 OCT | 左眼（OS） | 无图 |
| `patient_266` | 右眼（OD） | SLO＋独立 OCT | 左眼（OS） | 有独立 OCT，缺彩照和 SLO |
| `patient_310` | 右眼（OD） | 彩照＋独立 OCT | 左眼（OS） | 无图 |

## 整例排除清单（25 个编号）

| 批内编号 | 右眼（OD）排除原因 | 左眼（OS）排除原因 |
|---|---|---|
| `patient_177` | 有独立 OCT，缺彩照和 SLO | 有独立 OCT，缺彩照和 SLO |
| `patient_184` | 有 SLO 和 OCTA 结构帧，缺独立 OCT | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_191` | 有独立 OCT，缺彩照和 SLO | 有独立 OCT，缺彩照和 SLO |
| `patient_198` | 有 SLO 和 OCTA 结构帧，缺独立 OCT | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_199` | 有 SLO 和 OCTA 结构帧，缺独立 OCT | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_200` | 有 SLO 和 OCTA 结构帧，缺独立 OCT | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_203` | 有 SLO 和 OCTA 结构帧，缺独立 OCT | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_245` | 仅有 SLO，缺独立 OCT | 仅有 SLO，缺独立 OCT |
| `patient_259` | 有独立 OCT，缺彩照和 SLO | 有 SLO 和 OCTA 结构帧，缺独立 OCT |
| `patient_276` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_277` | 有彩照和 OCTA 结构帧，缺独立 OCT | 仅有彩照，缺独立 OCT |
| `patient_278` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_279` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_280` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_281` | 有彩照和 OCTA 结构帧，缺独立 OCT | 仅有彩照，缺独立 OCT |
| `patient_284` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_291` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_294` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_302` | 有独立 OCT，缺彩照和 SLO | 有独立 OCT，缺彩照和 SLO |
| `patient_303` | 有独立 OCT，缺彩照和 SLO | 有独立 OCT，缺彩照和 SLO |
| `patient_305` | 仅有 OCTA 结构帧，缺彩照、SLO 和独立 OCT | 仅有 OCTA 结构帧，缺彩照、SLO 和独立 OCT |
| `patient_306` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_307` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_309` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |
| `patient_312` | 有彩照和 OCTA 结构帧，缺独立 OCT | 有彩照和 OCTA 结构帧，缺独立 OCT |

## 双眼保留清单（99 个编号）

每个编号的右眼（OD）和左眼（OS）均具备所需影像。下表按编号区间分组，逐项列出纳入的编号。

| 编号区间 | 个数 | 双眼均纳入的批内编号 |
|---|---:|---|
| 170–179 | 4 | `patient_175`、`patient_176`、`patient_178`、`patient_179` |
| 180–189 | 7 | `patient_181`、`patient_182`、`patient_183`、`patient_185`、`patient_186`、`patient_187`、`patient_189` |
| 190–199 | 7 | `patient_190`、`patient_192`、`patient_193`、`patient_194`、`patient_195`、`patient_196`、`patient_197` |
| 200–209 | 6 | `patient_201`、`patient_204`、`patient_205`、`patient_206`、`patient_207`、`patient_209` |
| 210–219 | 8 | `patient_210`、`patient_212`、`patient_213`、`patient_214`、`patient_215`、`patient_217`、`patient_218`、`patient_219` |
| 220–229 | 10 | `patient_220`、`patient_221`、`patient_222`、`patient_223`、`patient_224`、`patient_225`、`patient_226`、`patient_227`、`patient_228`、`patient_229` |
| 230–239 | 10 | `patient_230`、`patient_231`、`patient_232`、`patient_233`、`patient_234`、`patient_235`、`patient_236`、`patient_237`、`patient_238`、`patient_239` |
| 240–249 | 8 | `patient_240`、`patient_241`、`patient_242`、`patient_243`、`patient_244`、`patient_247`、`patient_248`、`patient_249` |
| 250–259 | 5 | `patient_250`、`patient_251`、`patient_252`、`patient_253`、`patient_257` |
| 260–269 | 8 | `patient_261`、`patient_262`、`patient_263`、`patient_264`、`patient_265`、`patient_267`、`patient_268`、`patient_269` |
| 270–279 | 6 | `patient_270`、`patient_271`、`patient_272`、`patient_273`、`patient_274`、`patient_275` |
| 280–289 | 7 | `patient_282`、`patient_283`、`patient_285`、`patient_286`、`patient_287`、`patient_288`、`patient_289` |
| 290–299 | 8 | `patient_290`、`patient_292`、`patient_293`、`patient_295`、`patient_296`、`patient_297`、`patient_298`、`patient_299` |
| 300–309 | 4 | `patient_300`、`patient_301`、`patient_304`、`patient_308` |
| 310–319 | 1 | `patient_311` |
