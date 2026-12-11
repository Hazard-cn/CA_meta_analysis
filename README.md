# 保护性耕作 Meta 分析

这里收录田间试验文献提取、处理与对照配对、原文复核的 Python 代码。当前工作集中在核查表格、正文、图片和补充材料。五张核心表沿用 v1.7 结构，候选配对需要逐项核实来源、方向、误差含义和独立重复数。

查看[脚本版本导航](docs/script-versions.md)，按任务查找 86 个历史和工作快照、入口文件及相邻版本差异。日常开发使用 `main`，历史脚本通过 `ca/` 开头的标签读取。

厦大同学请从[出版社全文 XML 下载任务](collaboration/xmu-xml/README.md)开始。目录内有 1,852 篇正文 XML 的 DOI、回执工具和原件交付说明。另有[补充材料 SI 任务](collaboration/xmu-xml/si/README.md)，先试取一份已知 Excel，再按 1,691 篇待查清单补查。

## 在另一台电脑上开始

```sh
git clone https://github.com/Hazard-cn/CA_meta_analysis.git
cd CA_meta_analysis
python -m venv .venv
```

Windows PowerShell 用 `.\.venv\Scripts\Activate.ps1` 激活环境。macOS 或 Linux 可用 `python3` 创建环境，再执行 `source .venv/bin/activate`。依赖版本取自 Windows 上的 Python 3.14 环境。下面的测试使用合成样例和模拟响应，可以离线运行。首次安装依赖需要访问软件包源。

```sh
python -m pip install -r requirements.txt
python -B -X utf8 -m unittest field_extract.test_pipeline field_extract_visual.test_visual field_extract_verified.test_read field_validation.test_scoring field_validation.test_scoped_estimands
python -B -X utf8 -m field_extract_checked.run --help
```

开始工作前可运行 `git pull --ff-only`。有写入权限的协作者可在自己的分支提交更改。其他读者可在自己的 GitHub 账号中 Fork 后提起 Pull Request。

## 从哪里读代码

[核对版提取入口](field_extract_checked/run.py) 依次读取来源、复查数值、核实配对证据并导出结果。[基础批处理入口](field_extract/run.py) 管理论文清单、四个并发位置、断点恢复和导出。[盲测流程](field_validation/blind_round.py) 固定抽样和判定规则，[评分代码](field_validation/score.py) 记录每个检查项的判断。

[五表结构](config/schema_v1_7.json) 定义文献、试验、处理、处理观测和比较的字段。[配对规则节选](reports/ca_management_evidence_20261206/保护性耕作管理差异_52项配对判定.md) 保留程序实际读取的 52 项管理差异和 6 项补充判断。`extraction_v6` 与 `production_extraction` 收录前期提取和 OCR 配对代码，历史重放还依赖当时的清单、基准及运行档案。

## 2026 年 12 月 10 日交接记录

本次发布取自 Windows 工作目录。同一版本至少要有 50 篇独立论文通过原文复核。前四轮各自的通过篇数为 [0](docs/progress/round1.json)、[3](docs/progress/round2.json)、[6](docs/progress/round3.json)、[0](docs/progress/round4.json)。第三轮有 25 篇待处理，第四轮有 52 篇待处理。各轮使用不同版本，不能把通过篇数相加。

第五轮已锁定 60 篇，当前目录尚缺该轮汇总结果。锁定清单登记的 32 个提取文件中，有 6 个与交接时的文件指纹不同，分别是 `field_extract/digitize.py`、`field_extract/gpt_vision.py`、`field_extract_visual/api.py`、`field_extract_scoped/estimands.py`、`field_extract_checked/read_sources.py` 和 `field_extract_checked/run.py`。需要复现该轮时，请使用对应的冻结代码、原始配对规则文件和该轮清单。当前代码与旧批次的科学复核结论应分别记录。

## 运行真实任务所需的本地材料

完整提取需要另行准备论文 PDF 和附件、逐篇清单、v1.7 代码本、OCR 与读图档案。请先核实 [本地路径定义](field_extract/library.py) 中的 `SERIES`、`OCR`、`FIG_INDEX`、`BOOK` 和 `REPORT`，以及清单内的实际路径。部分历史工具依赖 Windows。读取原文文本还需要 Poppler 的 `pdftotext`。接续已有任务时应使用对应的检查点、费用账本和原始指纹。

服务凭据由各机器在本地配置。离线检查无需密钥。真实批次按 [项目工作约定](AGENTS.md) 执行，Mac mini 上的当前批次入口以该机器的 `post_trial_revision/CURRENT.json` 中的 `batch_entrypoint` 为准。
