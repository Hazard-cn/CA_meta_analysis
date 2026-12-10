# 脚本版本导航

2026 年 12 月 10 日整理。日常开发从 [main](../README.md) 开始，历史代码通过下方标签查看。点击版本名打开该版完整的脚本清单，点击文件名直达入口，点击「对比」查看与上一份快照的差异。

## 按任务找入口

提取田间试验数据从 [核对版入口](../field_extract_checked/run.py) 开始。查看五表生成逻辑可读 [导出模块](../field_extract/export.py)。要追查某轮盲测，先看 [样本冻结](../field_validation/blind_round.py)、[分版本运行](../field_validation/run_predictions.py) 和 [评分](../field_validation/score.py)。

查早期试点时，文献筛选、表格 OCR、生产提取和 OCR 配对各有自己的版本号。v3.1 交接包有 119 个 Python 文件，后来的开发目录有 123 个。生产提取的 v5.11 标签对应评估基线，之后的工作副本另存。

## 在本机比较两个版本

在克隆的仓库中执行以下命令。第一条只取回本次归档的标签。后两条分别查看变更文件和某一个文件的具体内容。

```sh
git fetch origin 'refs/tags/ca/*:refs/tags/ca/*'
git diff --stat ca/field/round-5 ca/field/workspace-20261210
git diff ca/field/round-5 ca/field/workspace-20261210 -- field_extract_checked/run.py
```

## 如何理解这些记录

共 86 个标签，覆盖 12 条工作线。标签保存经过检查的 Python 源码。历史目录中的配置、原文、数据、模型回执和凭据需在本地另行准备。部分代码含针对原环境的路径和依赖。含个人目录或云盘地址的公开副本以「路径已替换」标注。

同一条工作线按版本排列，便于比较。归档提交日期记录本次整理时间。每版的原始开发顺序、科学复核状态和是否能独立重跑，需要结合对应的发行记录与输入材料判断。

盲测第一、二轮按各自的 SHA-256 清单从第三轮副本还原。第三至五轮还包括冻结目录内的验证脚本。第五轮锁定的 32 个提取文件有 6 个和当前工作副本不同。比较整个目录时，另有 4 个验证脚本发生变化、4 个文件新增。

OCR 配对 v8 按当时的清单找回 69/72 个 Python 文件。缺少原版的 `figure_ingest.py`、`ocr_interpreter.py` 和 `replay_ingest.py`。标记为 `v8-partial` 的标签仅供查看已找回的部分，比较时其中的文件缺口应按缺件解释。

## 田间提取与盲测

从原文提取到五表导出，按轮次追踪盲测。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [round-1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/round-1) | 12 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/8cdb82bfb8d70a481c4aa75f26b6162dc21c7de7/field_extract/run.py) | 起点 | 12 个提取文件逐一匹配。按本轮清单从第三轮副本还原，仅含清单列出的文件。 |
| [round-2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/round-2) | 17 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/f81de1e3428a318f4b08da90afca9476060e2305/field_extract_visual/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/8cdb82bfb8d70a481c4aa75f26b6162dc21c7de7..f81de1e3428a318f4b08da90afca9476060e2305) | 17 个提取文件逐一匹配。按本轮清单从第三轮副本还原，仅含清单列出的文件。 |
| [round-3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/round-3) | 34 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/75607841a39c9ceb49f2ffa2e264d82569ba79b7/field_extract_verified/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/f81de1e3428a318f4b08da90afca9476060e2305..75607841a39c9ceb49f2ffa2e264d82569ba79b7) | 23 个提取文件逐一匹配。另附当轮 locked_code 中的验证脚本。 |
| [round-4](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/round-4) | 44 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/529ee5278988c876397f719f825a5ccc99b91119/field_extract_scoped/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/75607841a39c9ceb49f2ffa2e264d82569ba79b7..529ee5278988c876397f719f825a5ccc99b91119) | 28 个提取文件逐一匹配。另附当轮 locked_code 中的验证脚本。 |
| [round-5](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/round-5) | 49 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/399a4645b4a1b8aeb28e43809a1f0f12fd8cba16/field_extract_checked/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/529ee5278988c876397f719f825a5ccc99b91119..399a4645b4a1b8aeb28e43809a1f0f12fd8cba16) | 32 个提取文件逐一匹配。另附当轮 locked_code 中的验证脚本。 |
| [workspace-20261210](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/field/workspace-20261210) | 53 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/4924c16b6d0df05c82d285a0797b76c3ebca49d5/field_extract_checked/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/399a4645b4a1b8aeb28e43809a1f0f12fd8cba16..4924c16b6d0df05c82d285a0797b76c3ebca49d5) | 当前 Windows 工作副本。Mac 批次入口由当地 CURRENT.json 指定。 |

## OCR 配对

配对与 OCR 复用。v8 尚缺 3 份原版脚本。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [before](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/pair/before) | 51 | [launch.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/1997b6d3087568fc6060eec170d729848663036f/extraction_v6/launch.py) | 起点 | 归档的改动前代码。 路径已替换。 |
| [v7](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/pair/v7) | 67 | [run_pairing_cohorts.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/7fc3a338443be11398c1c142e0feb594cdb6002d/extraction_v6/run_pairing_cohorts.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/1997b6d3087568fc6060eec170d729848663036f..7fc3a338443be11398c1c142e0feb594cdb6002d) | D 盘保留的 v7 副本。 路径已替换。 |
| [v8-partial](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/pair/v8-partial) | 69 | [run_pairing_cohorts.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/092c68e0506e3e35d0b02bbb3f85cf3dc914af9b/extraction_v6/run_pairing_cohorts.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/7fc3a338443be11398c1c142e0feb594cdb6002d..092c68e0506e3e35d0b02bbb3f85cf3dc914af9b) | 清单中 72 个 Python 文件找回 69 个。缺少 figure_ingest.py、ocr_interpreter.py、replay_ingest.py。 路径已替换。 |
| [workspace-20261210](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/pair/workspace-20261210) | 73 | [run_pairing_cohorts.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/2d2c590906af1c00c50db4e6b8ae82c668a7a1db/extraction_v6/run_pairing_cohorts.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/092c68e0506e3e35d0b02bbb3f85cf3dc914af9b..2d2c590906af1c00c50db4e6b8ae82c668a7a1db) | 现有 OCR 配对代码，包含 v8 清单形成后的修改。 路径已替换。 |

## 生产提取

早期生产提取、分层判定与离线回放。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [initial](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/initial) | 10 | [ingress.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/72bd554f005378987796dae2dd45fca198fe2b07/production_extraction/ingress.py) | 起点 | 本地归档目录，按目录名记版。 |
| [v2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v2) | 17 | [offline_replay.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/1a05e5ddb86bc0130d63ae1c3cea32309b360850/production_extraction/offline_replay.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/72bd554f005378987796dae2dd45fca198fe2b07..1a05e5ddb86bc0130d63ae1c3cea32309b360850) | 本地归档目录，按目录名记版。 |
| [v3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v3) | 26 | [prepare.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/e96daaff6cd746e9f889dffae416e533921048c7/production_extraction/prepare.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/1a05e5ddb86bc0130d63ae1c3cea32309b360850..e96daaff6cd746e9f889dffae416e533921048c7) | 本地归档目录，按目录名记版。 |
| [v4](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v4) | 20 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/b876c98a5bcbca8cd573d4b0b0e94baa02bbb6f8/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/e96daaff6cd746e9f889dffae416e533921048c7..b876c98a5bcbca8cd573d4b0b0e94baa02bbb6f8) | 本地归档目录，按目录名记版。 |
| [v5](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5) | 23 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/81fd32e66916ec186991e4f99f25ac91238b123f/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/b876c98a5bcbca8cd573d4b0b0e94baa02bbb6f8..81fd32e66916ec186991e4f99f25ac91238b123f) | 本地归档目录，按目录名记版。 |
| [v5.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.1) | 16 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/adb7d5cf819963230c67f484ef6e2233a2a8b87b/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/81fd32e66916ec186991e4f99f25ac91238b123f..adb7d5cf819963230c67f484ef6e2233a2a8b87b) | 本地归档目录，按目录名记版。 |
| [v5.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.2) | 19 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/0c1af36c2495323dc3248b64cca8e40c0feb4bfa/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/adb7d5cf819963230c67f484ef6e2233a2a8b87b..0c1af36c2495323dc3248b64cca8e40c0feb4bfa) | 本地归档目录，按目录名记版。 |
| [v5.3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.3) | 21 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/8181c2a9d46d67101fab4c3d9fb19b400d26a4c8/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/0c1af36c2495323dc3248b64cca8e40c0feb4bfa..8181c2a9d46d67101fab4c3d9fb19b400d26a4c8) | 本地归档目录，按目录名记版。 |
| [v5.3.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.3.1) | 21 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/0940d2d4819d065e2da28b86fb5a0c5fbbff11a9/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/8181c2a9d46d67101fab4c3d9fb19b400d26a4c8..0940d2d4819d065e2da28b86fb5a0c5fbbff11a9) | 本地归档目录，按目录名记版。 |
| [v5.4](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.4) | 24 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/9fd4898d0953b58cb1799964f70791f545cbb00d/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/0940d2d4819d065e2da28b86fb5a0c5fbbff11a9..9fd4898d0953b58cb1799964f70791f545cbb00d) | 本地归档目录，按目录名记版。 |
| [v5.5](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.5) | 25 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/7dc25a3142240f0c1d7f08fe227dbc6a4eb35c88/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/9fd4898d0953b58cb1799964f70791f545cbb00d..7dc25a3142240f0c1d7f08fe227dbc6a4eb35c88) | 本地归档目录，按目录名记版。 |
| [v5.5.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.5.1) | 25 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/bf607bc44391dae964bfef40d3704c8c9df05b5d/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/7dc25a3142240f0c1d7f08fe227dbc6a4eb35c88..bf607bc44391dae964bfef40d3704c8c9df05b5d) | 本地归档目录，按目录名记版。 |
| [v5.6](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/7d3e6dcbf74339f6ed6d0d10207b0133f3f77b33/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/bf607bc44391dae964bfef40d3704c8c9df05b5d..7d3e6dcbf74339f6ed6d0d10207b0133f3f77b33) | 本地归档目录，按目录名记版。 |
| [v5.6.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6.1) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/05c47395fbfc470570dcf2733713a7b28c93a33d/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/7d3e6dcbf74339f6ed6d0d10207b0133f3f77b33..05c47395fbfc470570dcf2733713a7b28c93a33d) | 本地归档目录，按目录名记版。 |
| [v5.6.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6.2) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/ce2c2952878c0326ad9868646d2d462ae868fab3/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/05c47395fbfc470570dcf2733713a7b28c93a33d..ce2c2952878c0326ad9868646d2d462ae868fab3) | 本地归档目录，按目录名记版。 |
| [v5.6.3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6.3) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/f0b1c404cebddab73b108a8dd034da773f35ddf3/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/ce2c2952878c0326ad9868646d2d462ae868fab3..f0b1c404cebddab73b108a8dd034da773f35ddf3) | 本地归档目录，按目录名记版。 |
| [v5.6.4](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6.4) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/2f11c689e5784b0ab6089d7e3c79cb1a95011d02/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/f0b1c404cebddab73b108a8dd034da773f35ddf3..2f11c689e5784b0ab6089d7e3c79cb1a95011d02) | 本地归档目录，按目录名记版。 |
| [v5.6.5](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.6.5) | 27 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/3503e1d3b5d962741728ec52c076a2e1af9f172b/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/2f11c689e5784b0ab6089d7e3c79cb1a95011d02..3503e1d3b5d962741728ec52c076a2e1af9f172b) | 本地归档目录，按目录名记版。 |
| [v5.7](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.7) | 29 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/cf9df163ed5670eaa9cd02af05355df195bab8f8/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/3503e1d3b5d962741728ec52c076a2e1af9f172b..cf9df163ed5670eaa9cd02af05355df195bab8f8) | 本地归档目录，按目录名记版。 |
| [v5.8](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.8) | 32 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/e9ecd86ac34d869beceea533cdece604d2b2cebf/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/cf9df163ed5670eaa9cd02af05355df195bab8f8..e9ecd86ac34d869beceea533cdece604d2b2cebf) | 本地归档目录，按目录名记版。 |
| [v5.9](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.9) | 34 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/912292ca2671ca1f539599ad32b8c9a40314d022/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/e9ecd86ac34d869beceea533cdece604d2b2cebf..912292ca2671ca1f539599ad32b8c9a40314d022) | 生产提取基线。 |
| [v5.10](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.10) | 39 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/af012864eb1549846daba44265658bbf08ed9f9b/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/912292ca2671ca1f539599ad32b8c9a40314d022..af012864eb1549846daba44265658bbf08ed9f9b) | 六篇离线回放。 |
| [v5.10.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.10.1) | 41 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/fc1feebe332672aeb31c1deb1abd3e1779bb7985/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/af012864eb1549846daba44265658bbf08ed9f9b..fc1feebe332672aeb31c1deb1abd3e1779bb7985) | 本机分支 v5.10 实际停在补丁版提交。 |
| [v5.11](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/v5.11) | 55 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/37b7a81de9f7336795f30e52e8511b57513a01bb/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/fc1feebe332672aeb31c1deb1abd3e1779bb7985..37b7a81de9f7336795f30e52e8511b57513a01bb) | 原 Git 标签所指的评估基线。 |
| [workspace-20261210](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/production/workspace-20261210) | 57 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/0c059739d3d31a265435e3b1fb393b61160c77b2/production_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/37b7a81de9f7336795f30e52e8511b57513a01bb..0c059739d3d31a265435e3b1fb393b61160c77b2) | 本机工作副本，含基线之后的更改。 相对评估基线新增 2 个文件、3 个文件的 Python 语法树变化。 |

## 早期提取

从 v2 逐篇提取到 v3.2 试点。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v2.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.1) | 11 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/f3c136d13f1e23a391d4302ad059d53aa0622f4e/scripts/run_extraction.py) | 起点 | 逐篇提取与校验。 |
| [v2.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.2) | 13 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/a9992676294653dc1878204de47272c4bda74033/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/f3c136d13f1e23a391d4302ad059d53aa0622f4e..a9992676294653dc1878204de47272c4bda74033) | 逐篇提取与校验。 |
| [v2.2.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.2.1) | 14 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/094b865c96a7a7231c38ef86c4bf8b1f03d0557b/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/a9992676294653dc1878204de47272c4bda74033..094b865c96a7a7231c38ef86c4bf8b1f03d0557b) | 逐篇提取与校验。 |
| [v2.3.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.3.0) | 18 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/edb58fff3d02e1f9ce286f57661ca3690cf9335a/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/094b865c96a7a7231c38ef86c4bf8b1f03d0557b..edb58fff3d02e1f9ce286f57661ca3690cf9335a) | 逐篇提取与校验。 |
| [v2.3.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.3.1) | 18 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/6ec20ada941c3ee31bb4974b846bf5856942bfd5/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/edb58fff3d02e1f9ce286f57661ca3690cf9335a..6ec20ada941c3ee31bb4974b846bf5856942bfd5) | 逐篇提取与校验。 |
| [v2.4.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.4.0) | 24 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/fa9f4e00bf81d0c707762b739bc080606c689e6f/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/6ec20ada941c3ee31bb4974b846bf5856942bfd5..fa9f4e00bf81d0c707762b739bc080606c689e6f) | 逐篇提取与校验。 |
| [v2.5.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.5.0) | 39 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/e1bd980afd20b2a824890d844833379301637e0c/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/fa9f4e00bf81d0c707762b739bc080606c689e6f..e1bd980afd20b2a824890d844833379301637e0c) | 逐篇提取与校验。 |
| [v2.6.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.6.0) | 51 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/1e84eaee469159706f55dc17d90d0cee278d74e7/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/e1bd980afd20b2a824890d844833379301637e0c..1e84eaee469159706f55dc17d90d0cee278d74e7) | 逐篇提取与校验。 |
| [v2.7.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.7.0) | 60 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/b4e9ee72f3455261dbf812e18d0116eb4f3b9ef2/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/1e84eaee469159706f55dc17d90d0cee278d74e7..b4e9ee72f3455261dbf812e18d0116eb4f3b9ef2) | 逐篇提取与校验。 |
| [v2.7.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.7.1) | 63 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/c543821f3f0ff60786fb62b597e220c9081be28a/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/b4e9ee72f3455261dbf812e18d0116eb4f3b9ef2..c543821f3f0ff60786fb62b597e220c9081be28a) | 逐篇提取与校验。 |
| [v2.8.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.0) | 71 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/23382e7f6764a7cad5cc8c9dd8235560928b8ee2/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/c543821f3f0ff60786fb62b597e220c9081be28a..23382e7f6764a7cad5cc8c9dd8235560928b8ee2) | 早期批处理与原文证据检查。 |
| [v2.8.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.1) | 73 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/2a53bf19838f4d9b1a2723e920849187d4e825ed/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/23382e7f6764a7cad5cc8c9dd8235560928b8ee2..2a53bf19838f4d9b1a2723e920849187d4e825ed) | 逐篇提取与校验。 |
| [v2.8.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.2) | 77 | [run_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/924b60929d66b7a7857d3db8087780aa3704e2d9/scripts/run_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/2a53bf19838f4d9b1a2723e920849187d4e825ed..924b60929d66b7a7857d3db8087780aa3704e2d9) | 逐篇提取与校验。 |
| [v2.8.3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.3) | 84 | [run_cost_optimized.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/71dd107d49ac7e6aabc2b581e34f9f96592b101b/scripts/run_cost_optimized.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/924b60929d66b7a7857d3db8087780aa3704e2d9..71dd107d49ac7e6aabc2b581e34f9f96592b101b) | 成本优化入口。 |
| [v2.8.4](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.4) | 89 | [run_semantic_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/7b8bef31200a539f19812361526440b8774a3d5b/scripts/run_semantic_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/71dd107d49ac7e6aabc2b581e34f9f96592b101b..7b8bef31200a539f19812361526440b8774a3d5b) | 来源语义计划与本地展开。 |
| [v2.8.5](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.5) | 91 | [run_full_review.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/db414078a05ad8385feb502c4b5bf094b5405ece/scripts/run_full_review.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/7b8bef31200a539f19812361526440b8774a3d5b..db414078a05ad8385feb502c4b5bf094b5405ece) | 全文复核。 |
| [v2.8.6](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v2.8.6) | 97 | [run_shared_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/a3473439b97ea4a1a543dab98e0b4345fbe55c9a/scripts/run_shared_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/db414078a05ad8385feb502c4b5bf094b5405ece..a3473439b97ea4a1a543dab98e0b4345fbe55c9a) | 共享提取计划和审核。 |
| [v3.0.0-dev-disk](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v3.0.0-dev-disk) | 98 | [run_shared_extraction.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/0dcd466aff262eb98e7075f7be775568c9a26d91/scripts/run_shared_extraction.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/a3473439b97ea4a1a543dab98e0b4345fbe55c9a..0dcd466aff262eb98e7075f7be775568c9a26d91) | 磁盘副本比该目录 Git 提交少 4 个脚本，保留差异。 |
| [v3.0.0-dev](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v3.0.0-dev) | 102 | [api_extract.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/db6176656ed948bfa89c2cb4a57cef53130beac5/scripts/api_extract.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/0dcd466aff262eb98e7075f7be775568c9a26d91..db6176656ed948bfa89c2cb4a57cef53130beac5) | 开发目录保留了 v2.8.6 的说明，按脚本和独立 Git 提交辨认。 |
| [v3.1.0-dev-handoff](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v3.1.0-dev-handoff) | 119 | [v3_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/7d841a354088e97ba80d62e8740073afcf7ac7bb/scripts/v3_pipeline.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/db6176656ed948bfa89c2cb4a57cef53130beac5..7d841a354088e97ba80d62e8740073afcf7ac7bb) | 旧交接包。119 个脚本与对应提交一致，比较时忽略换行。 |
| [v3.1.0-dev](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v3.1.0-dev) | 123 | [v3_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/e645cd9043ef096e2b288d810cfea49720e9b298/scripts/v3_pipeline.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/7d841a354088e97ba80d62e8740073afcf7ac7bb..e645cd9043ef096e2b288d810cfea49720e9b298) | 开发版，包含 OCR 导入。 |
| [v3.2.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/extract/v3.2.0) | 145 | [v32_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/606715a3659293a9c4e039742501f9486252e809/scripts/v32_pipeline.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/e645cd9043ef096e2b288d810cfea49720e9b298..606715a3659293a9c4e039742501f9486252e809) | 十篇试点，入口为 v32 系列。 |

## v3.1 补漏与复核

只比较复核包内的提取模块，外部调度脚本另计。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [base](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/repair/base) | 125 | [v3_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/b29e2d221a42a638f272cf6036e799c53f8f2f82/scripts/v3_pipeline.py) | 起点 | v3.1 复核包中的提取脚本，按目录分别保留。 |
| [repair](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/repair/repair) | 125 | [v3_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/b29e2d221a42a638f272cf6036e799c53f8f2f82/scripts/v3_pipeline.py) | 脚本完全相同 | v3.1 复核包中的提取脚本，按目录分别保留。 |
| [twelve](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/repair/twelve) | 125 | [v3_pipeline.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/16d2e284c8d4d3b74b8d80e5d98207b94dcade69/scripts/v3_pipeline.py) | 仅换行或 BOM | v3.1 复核包中的提取脚本，按目录分别保留。 124 个文件只有换行或 BOM 差异。 |

## 文献筛选

文献筛选。与同号的提取版本分开查找。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2) | 7 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/f51a31ae631cb95a554c4e3290a5fea9970d546f/screening_v2.py) | 起点 | 题录和全文筛选，版本号单独计算。 |
| [v2.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2.1) | 9 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/00d32e633e49213692b318be4de91fc09bb18b99/screening_v2.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/f51a31ae631cb95a554c4e3290a5fea9970d546f..00d32e633e49213692b318be4de91fc09bb18b99) | 题录和全文筛选，版本号单独计算。 |
| [v2.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2.2) | 10 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/27d4679f7fc9b72eea8f183bcde157ddaaa4ec93/screening_v2.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/00d32e633e49213692b318be4de91fc09bb18b99..27d4679f7fc9b72eea8f183bcde157ddaaa4ec93) | 题录和全文筛选，版本号单独计算。 |
| [v2.3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2.3) | 11 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/cfa6db4ab05c113307931d5bb176a780b2c6ffdd/screening_v2.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/27d4679f7fc9b72eea8f183bcde157ddaaa4ec93..cfa6db4ab05c113307931d5bb176a780b2c6ffdd) | 题录和全文筛选，版本号单独计算。 |
| [v2.3.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2.3.1) | 13 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/ee792a72e8b45ecaaca40005bc556e54d217a10c/screening_v2.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/cfa6db4ab05c113307931d5bb176a780b2c6ffdd..ee792a72e8b45ecaaca40005bc556e54d217a10c) | 题录和全文筛选，版本号单独计算。 |
| [v2.3.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/screen/v2.3.2) | 14 | [screening_v2.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/d0c061fcdf44bae9bc1f9cd448a86c01af6a52ef/screening_v2.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/ee792a72e8b45ecaaca40005bc556e54d217a10c..d0c061fcdf44bae9bc1f9cd448a86c01af6a52ef) | 题录和全文筛选，版本号单独计算。 |

## 表格 OCR

表格识别、版面恢复与质量核查。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v1.3.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.3.0) | 8 | [staged_runner.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/3f837d57fd090e7570ab1b9890d8330046a6b880/staged_runner.py) | 起点 | 早期 Colab 识别入口。 |
| [v1.4.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.4.0) | 6 | [run_cell.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/1b58a29cf8d5cbf8bac4bf50a1199a9f9f936f82/run_cell.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/3f837d57fd090e7570ab1b9890d8330046a6b880..1b58a29cf8d5cbf8bac4bf50a1199a9f9f936f82) | 表格识别与版面恢复。 |
| [v1.4.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.4.1) | 6 | [run_region_ocr.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/601b322b8d929cf5996e2432cf7da52bd3d2f6e6/run_region_ocr.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/1b58a29cf8d5cbf8bac4bf50a1199a9f9f936f82..601b322b8d929cf5996e2432cf7da52bd3d2f6e6) | 表格识别与版面恢复。 |
| [v1.5.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.5.0) | 16 | [run_dev20.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/ffb0475c5c5a44e451cfc26e86a2062c9298b1bc/run_dev20.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/601b322b8d929cf5996e2432cf7da52bd3d2f6e6..ffb0475c5c5a44e451cfc26e86a2062c9298b1bc) | 表格识别与版面恢复。 路径已替换。 |
| [v1.6.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.6.0) | 23 | [run_new10.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/c8d599a5b96e8f974c5b79ff2adc76e9e53648e2/run_new10.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/ffb0475c5c5a44e451cfc26e86a2062c9298b1bc..c8d599a5b96e8f974c5b79ff2adc76e9e53648e2) | 表格识别与版面恢复。 |
| [v1.6.0-local](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.6.0-local) | 23 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/b325ee575b8779c6a14c9f0ef500443567c4d588/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/c8d599a5b96e8f974c5b79ff2adc76e9e53648e2..b325ee575b8779c6a14c9f0ef500443567c4d588) | 表格识别与版面恢复。 |
| [v1.6.0-local2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.6.0-local2) | 23 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/1827b77a95fb69b5fd0bf66ddc026eae32169530/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/b325ee575b8779c6a14c9f0ef500443567c4d588..1827b77a95fb69b5fd0bf66ddc026eae32169530) | 表格识别与版面恢复。 |
| [v1.7.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.7.0) | 26 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/936208700fbfe554408a0c9fc2f2935aa29cd441/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/1827b77a95fb69b5fd0bf66ddc026eae32169530..936208700fbfe554408a0c9fc2f2935aa29cd441) | 表格识别与版面恢复。 |
| [v1.8.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.8.0) | 30 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/ea512a73b36ffb705cfd0cfb4b187467eb9753ba/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/936208700fbfe554408a0c9fc2f2935aa29cd441..ea512a73b36ffb705cfd0cfb4b187467eb9753ba) | 表格识别与版面恢复。 |
| [v1.8.1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.8.1) | 30 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/62a4a771e6d6f6a43015d86a049b6d079a177ee1/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/ea512a73b36ffb705cfd0cfb4b187467eb9753ba..62a4a771e6d6f6a43015d86a049b6d079a177ee1) | 表格识别与版面恢复。 |
| [v1.8.2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.8.2) | 30 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/036900a1e2e2e5d97aab30cbfebf6576e5ed2856/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/62a4a771e6d6f6a43015d86a049b6d079a177ee1..036900a1e2e2e5d97aab30cbfebf6576e5ed2856) | 表格识别与版面恢复。 |
| [v1.8.3](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.8.3) | 30 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/82a96648069baaeae1c3ef3cbc68bbf425d2ab3c/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/036900a1e2e2e5d97aab30cbfebf6576e5ed2856..82a96648069baaeae1c3ef3cbc68bbf425d2ab3c) | 表格识别与版面恢复。 |
| [v1.9.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/ocr/v1.9.0) | 43 | [run_local.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/29f8386bc3914fd6bd3bcf21fb3efbe1334c277a/run_local.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/82a96648069baaeae1c3ef3cbc68bbf425d2ab3c..29f8386bc3914fd6bd3bcf21fb3efbe1334c277a) | 表格识别与版面恢复。 |

## Mac 表格识别

Mac 侧 OCR 运行脚本。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v1.9.0](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/macocr/v1.9.0) | 31 | [run_local_mac.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/30b341f09f4af02427dfe9f8932a1af40b5141eb/runtime/run_local_mac.py) | 起点 | 历史 Mac OCR 运行包。 路径已替换。 |

## OCR 断点恢复

批处理断点保存与恢复。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v1](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/guard/v1) | 18 | [coordinator.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/08a4def42225f541f238a24e805852461a4ee0f7/coordinator.py) | 起点 | OCR 排队、检查点与断点恢复。 |
| [v2](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/guard/v2) | 27 | [coordinator.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/8f9501911088bfc61353e9870d03aa1d475fbc9b/coordinator.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/08a4def42225f541f238a24e805852461a4ee0f7..8f9501911088bfc61353e9870d03aa1d475fbc9b) | OCR 排队、检查点与断点恢复。 |

## Windows 混合提取

Windows 混合提取工具。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [handoff-20261119](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/windows/handoff-20261119) | 4 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/324bb241ede2cc4b5634fb3eb974de65a566ee0a/tools/windows_extraction/run.py) | 起点 | 混合提取交接包中的 Windows 脚本。 |
| [workspace-20261210](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/windows/workspace-20261210) | 14 | [run.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/a00cb3e8f6e6b9bbdb0c80d8042cc64fc379d56e/tools/windows_extraction/run.py) | [对比](https://github.com/Hazard-cn/CA_meta_analysis/compare/324bb241ede2cc4b5634fb3eb974de65a566ee0a..a00cb3e8f6e6b9bbdb0c80d8042cc64fc379d56e) | Windows 侧混合提取工具。 |

## 图形读数

图形识别、坐标与预算管理。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [20261201](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/figures/20261201) | 18 | [launch.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/42db152219f6a371903c1f2110e8b1f8dada1b2e/figure_run/launch.py) | 起点 | 图形识别分支的历史入口。 路径已替换。 |

## Mac 历史队列

历史队列。当前 Mac 批次以该机的 CURRENT.json 为准。

| 版本 | 脚本数 | 入口 | 差异 | 用途与来源 |
| --- | ---: | --- | --- | --- |
| [v7-raster](https://github.com/Hazard-cn/CA_meta_analysis/tree/ca/queue/v7-raster) | 6 | [queue_entry.py](https://github.com/Hazard-cn/CA_meta_analysis/blob/5986d8ed79a45378dfff4f7ed5682129c58c89ca/queue_entry.py) | 起点 | 旧交接包的 Mac 队列，仅作追溯。 |
