# 厦大文献协作总入口

这里有两项任务：获取出版社全文 XML，以及作者随论文发表的补充材料（SI）。两份 DOI 清单有重叠，同一篇论文的正文和附件分别记录。

**正文 XML**　[1,852 篇 DOI 清单](tasks.csv)，共 38 批。先认领一个空闲批次，从中试取 3 篇，核对 DOI、题名和正文。[正文下载与回执步骤](#正文-xml)

**补充材料 SI**　[1,691 篇 DOI 清单](si/tasks.csv)，共 34 批。先用已知有 Excel 附件的论文 `CA001384`（DOI `10.1016/j.fcr.2017.11.011`）试取，分别记录能否列出目录、能否下载原件。[SI 试取与交付步骤](#补充材料-si)

**交付位置**　两项任务都把允许交付的原件连同对应回执按批打成 ZIP，上传到[厦大 XML 收件夹（Google Drive）](https://drive.google.com/drive/folders/102yERMupPQbJUm9s0uKYEcH4vVuqZ87O)。请使用收到共享邀请的 Google 账号。正文回执用 [receipt.py](receipt.py) 生成，提交到 `collaboration/xmu-xml/results/`。附件回执按 [SI 模板](si/receipt-template.csv) 填写，提交到 `collaboration/xmu-xml/si/results/`。没有可交付原件时只交回执。两类回执都用 Pull Request（PR）提交到本仓库的 `main`。

## 给接手的 Codex

> 请先读完本页，查看仓库的 Issues、已合并的回执和待合并的 PR，避免重复工作。分别完成正文 3 篇试取和 SI 已知 Excel 试取，说明各自成功或受阻的环节。需要账号登录时请我本人处理。每项试取核实后再继续处理对应批次，按本页格式交付原件和回执。

请使用本人获准使用的厦大机构和出版商渠道。新电脑可用以下命令一次取得两份清单、回执工具和模板。下面的本地命令以 `collaboration/xmu-xml/` 为工作目录，XML 回执工具仅需 Python 3.9 或以上版本。

```sh
git clone https://github.com/Hazard-cn/CA_meta_analysis.git
cd CA_meta_analysis/collaboration/xmu-xml
```

## 正文 XML

2026 年 12 月 11 日的原始清单有 2,758 篇。前一轮取得出版社全文 905 篇，另有 1 篇只返回撤回通知，其余 1,852 篇当时返回 HTTP 403。本目录逐一与这 1,852 篇的开放渠道复查清单核对。部分论文已有从 PDF 转出的 XML 或作者稿，仍缺出版社原生 XML。厦大实际可取得的篇数以逐篇结果为准。

每行是一篇，`paper_id` 是固定文件名，`doi` 是主 DOI。三行另有 `alternate_doi`，来自之前的补查记录，只在同一行内尝试，须核对题名、期刊和年份。题名取自索引，14 行另附 `project_title_to_compare`，请同时核对原清单题名。有差异且身份不确定时记为 `needs_review`。

先做 `priority=tables` 的 621 篇，这些论文各有至少一张结构难以从 PDF 还原的表。其余 1,231 篇排在后面。按此顺序分成 B001 至 B038，每批最多 50 篇，最后一批 2 篇。认领时在[仓库 Issues](https://github.com/Hazard-cn/CA_meta_analysis/issues) 查批号，再查已合并的 `results/` 回执和[尚未合并的 PR](https://github.com/Hazard-cn/CA_meta_analysis/pulls)。为首个空闲批次建一个标题为 `[XMU XML] B001` 的 Issue，替换实际批号。接续已有批次时在原 Issue 留言，写明所接的编号范围。跳过已交付或他人正在处理的编号；重试失败项时引用上次回执。

### 怎样下载和判断

用清单 DOI 打开出版记录，先核对题名、期刊和年份。持有相应权限时，可用 Elsevier Article Retrieval API 的 `GET /content/article/doi/{doi}`，指定 `view=FULL` 和请求头 `Accept: text/xml`。API 密钥只在本人设备配置。具体文章与返回格式受机构和 API 权限限制。若试取全部被拒，先核实本机是否已获准使用该接口，再决定是否继续该批。遇到限流按服务返回的等待时间暂停。[接口说明](https://dev.elsevier.com/documentation/ArticleRetrievalAPI.wadl) · [权限和错误说明](https://dev.elsevier.com/tecdoc_article_access.html)

原文件按 `<paper_id>.xml` 命名，保留收到的原始字节、字符编码、表格和脚注，不转存、不重新排版。打开文件核对文章自身元数据的 DOI、题名和实际研究正文，尤其留意勘误、撤回通知和只有摘要的响应。表格不是每篇必有。HTTP 200、参考文献里的 DOI、PDF 转出的 GROBID/TEI、补充附件或网页另存为 XML 都不能单独作为成功依据。

### 每批交什么

**在仓库外准备原件。** 为本次交付建立独立目录，例如与仓库同级的 `xmu-private/B001/`。将已核对且许可允许向项目接收人交付的 `<paper_id>.xml` 放在目录顶层。若授权仅限本机或校内使用，原件保留在获准的位置，回执记为 `local_only`。

**公开交一张回执。** 有合格原件的记录由 [receipt.py](receipt.py) 生成。`structured_xml` 表示原生 XML 有正文段落，`text_xml` 表示仅有连续的纯文本正文。两者都要先人工或逐篇对照核实文件身份和全文范围；工具只检查可识别的格式和文件一致性。程序可识别 Elsevier 全文响应和常见 JATS。遇到其他合法格式时，先记 `needs_review` 并交负责人复核。

其余**实际尝试过**的论文在私有批次目录建 `outcomes.csv`，UTF-8，表头固定为 `paper_id,status`。每行填清单中的真实编号和一个状态。无全文权限填 `no_access`，确认只有摘要、PDF 或其他替代格式填 `no_xml`，限流、超时或临时故障填 `retry`，身份或正文待核填 `needs_review`，交付受限填 `local_only`。同一篇在同一回执只列一次。未尝试的行留在任务清单即可。

在本目录运行以下命令。示例中的批号和日期换成实际值，同批同日第二次提交使用 `02`。每个回执使用独立的私有批次目录，只包含该次尝试。程序会创建 `results/`，并拒绝覆盖已有回执。

```sh
python receipt.py make ../../../xmu-private/B001 results/B001-2026-12-11-01.csv
python receipt.py check results/B001-2026-12-11-01.csv --xml-dir ../../../xmu-private/B001
```

回执列依次为 `paper_id,doi,status,returned_doi,bytes,sha256`。成功行记录 XML 自报的 DOI、原文件字节数和 SHA-256；其他行的后三列留空。部分完成也可提交，检查输出中的分母是整批篇数。没有可交付的原件时，直接提交回执 CSV，无需创建空 ZIP。

### 将 ZIP 上传到 Google Drive

回执检查通过后，把本次成功行对应的所有 `<paper_id>.xml` 和刚生成的回执 CSV 放在 ZIP 顶层。ZIP 与回执使用相同的文件名主干，例如 `B001-2026-12-11-01.zip` 和 `B001-2026-12-11-01.csv`。用于生成回执的 `outcomes.csv` 留在本机。

打开[厦大 XML 收件](https://drive.google.com/drive/folders/102yERMupPQbJUm9s0uKYEcH4vVuqZ87O)，用已获授权的账号将 ZIP 上传到文件夹顶层。等上传完成，确认文件夹里显示的包名和大小与本地一致。若提示需要访问权限，先核对登录账号；仍无法上传时保留本地 ZIP，在 PR 写明“待上传”。补交时沿用对应的回执和包名，新一次尝试则使用新序号。

### 将 CSV 提交到 GitHub 并签收

在最新 `main` 上为本次回执建分支，再运行上面的生成与核验命令。有仓库写权限时，在本目录执行：

```sh
git switch main
git pull --ff-only
git switch -c xmu/b001-20261211-01
# 在这里生成并检查本次回执
git add -- results/B001-2026-12-11-01.csv
git diff --cached --stat
git commit -m "Add XMU XML receipt for B001 attempt 01"
git push -u origin HEAD
```

在 GitHub 开 Pull Request，目标选 `Hazard-cn/CA_meta_analysis` 的 `main`。无直接推送权限时，在自己的 Fork 中按相同步骤提交分支，再向原仓库开 PR。正文 XML 的 PR 只提交 `collaboration/xmu-xml/results/` 下的本次回执 CSV。正文注明批号、认领 Issue、实际尝试篇数和各状态篇数。有原件时写明 ZIP 文件名和上传状态；没有可交付原件时注明“仅交回执”。XML、ZIP、单个文件的下载链接及私人账号信息均不写入公开仓库或 PR。

负责人收到原件后，在本目录对解包后的文件运行上面的 `check --xml-dir`。仅审核公开回执时可省略 `--xml-dir`，这只检查回执格式。成功行的文件集合、DOI、字节数和 SHA-256 全部匹配，且抽核题名及正文无误后，在 PR 回记实际收到的篇数。回执提交、原件签收分别记录。未尝试或待重试的编号留在认领 Issue，下一次用新的回执文件续交。

## 补充材料 SI

### 第一步：用一份已知 Excel 验证厦大权限

测试论文为 `CA001384`，项目编号 `S66bb539d4a0e193c`，DOI 为 `10.1016/j.fcr.2017.11.011`。在可识别厦大身份的网络环境下，用自己的 Key 通过请求头 `X-ELS-APIKey` 请求以下目录。不要把密钥写进仓库、回执或网址。

```http
GET https://api.elsevier.com/content/object/doi/10.1016/j.fcr.2017.11.011?view=META
```

在目录中找到 `mmc1.xlsx` 后，沿该条目返回的对象链接取实际 Excel 文件。核对文件能作为工作簿打开，并记录**目录和附件各自的 HTTP 状态**。项目已有原件名为 `1-s2.0-S0378429017312601-mmc1.xlsx`，共 **165872 字节**，SHA-256 为 `591680823bc0f8157898a76557165b09305ab6ddaa89f6eb4f89bb55b8801147`。目录可列、对象可取且指纹一致时，提交一张 `SI-PILOT` 回执即可，已有原件无需重复上传。若文件可读但指纹不同，记为 `needs_review`，保留版本差异供复核。

这篇在人大查附件目录曾返回 403，但出版社公开链接能下载该 Excel。只从公开链接下载成功，应注明 `publisher_public`，厦大目录权限仍待验证。另一篇 `CA001290`（DOI `10.1016/j.apsoil.2016.01.017`）此前用人大 Key 列出了两个 PDF 和一个 Excel，取回的 Excel 与本地原件指纹一致，可供排查流程时对照。厦大试取成功只确认该篇本次请求。若试取未通过，先交试取回执并核对机构/API 授权，等查明情况再启动批量请求。[Elsevier 对象接口](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl) · [API 授权说明](https://dev.elsevier.com/api_key_settings.html) · [厦大 ScienceDirect 说明](https://library.xmu.edu.cn/info/5231/13543062.htm)

### 第二步：按批查缺少研究附件的论文

2026 年 12 月 11 日的全库清单共 2,758 篇。以**附件目录 HTTP 403**为筛选条件得 1,852 篇，逐篇对照归档文件后排除已有实质附件的 161 篇，留下 **1,691 篇**。本清单按发布时的归档状态冻结，已排除刚补到 Word 附件的 DOI `10.1016/j.still.2019.05.006`。其中 10 篇仅存数据共享声明，仍须查找研究附件。人大已有可读附件目录的论文全部排除，包括此前核查过的 626 篇。这 626 篇中已定位可读的 KML 坐标文件由原任务处理。试取论文也单独登记。外部仓储的受限数据沿仓储自己的申请流程处理。

清单一行一篇，按 `SI001` 至 `SI034` 分批，每批最多 50 篇。优先查原文提到具体补表号的 8 篇，再查出现补充材料章节的 26 篇；`未标注` 表示原文提示清单没有该标记。开始前在[仓库 Issues](https://github.com/Hazard-cn/CA_meta_analysis/issues) 和[现有 PR](https://github.com/Hazard-cn/CA_meta_analysis/pulls) 搜索批号，用 `[XMU SI] SI001` 这样的标题认领。接续同批时先查已经提交的 SI 回执。

每篇先按 DOI 查 `view=META`，核实题名或文章标识，再按目录逐项取研究附件。保留作者或出版社提供的原始文件名和字节，包括 Excel、CSV、Word、PDF、ZIP 等。确认文件格式和实际内容，例如 Excel 应能打开，PDF 应以 PDF 阅读器打开。登录页面、错误响应和只有元数据的响应不能记为原件。目录完整且仅有期刊标识、排版图片或共享声明时，记为未列研究附件。目录被拒、附件下载被拒和暂时限流分别记录。原文或出版社给出了明确公开链接时可另行尝试，保留实际取得途径。429 或临时故障按服务提示稍后重试。

### 第三步：交 SI 原件和回执

**回执。** 复制[SI 回执模板](si/receipt-template.csv)，按 UTF-8 CSV 填写。每个研究附件一行，同篇有多个附件就重复填写 `paper_id` 和 DOI。没有取得附件也要为实际尝试的论文留行。按论文计数时按 `paper_id` 去重。只交实际尝试过的行。

回执前两列使用清单中的 `paper_id,doi`。在 `catalog_http,object_http` 中分别填两次实际响应码，未请求或未收到响应时留空。`route` 填 `elsevier_api` 或 `publisher_public`，按实际尝试分行。`object_ref` 填目录给出的对象标识（如有）。取到并允许交付的文件填 `filename,bytes,sha256`，指纹为原始文件的 64 位小写十六进制 SHA-256。试取文件匹配时也填这三列。

| status | 填写条件 |
| --- | --- |
| `pilot_match` | 试取附件与已知指纹一致。结合目录状态与实际途径判断权限。 |
| `downloaded` | 取得研究附件原件，已核对格式且允许向项目交付。 |
| `no_research_si` | 已完整读取出版社目录，未列研究附件。 |
| `no_access` | 目录或具体对象被拒，保留对应 HTTP 状态。 |
| `retry` | 限流、超时或服务临时异常，仍待重试。 |
| `needs_review` | 对象缺失、身份或格式可疑、目录不完整，或版本待核。 |
| `local_only` | 原件访问或交付受限，只在许可允许的位置保留。 |

**上传原件。** 把同次交付的 `downloaded` 文件按 `<paper_id>/<原文件名>` 存放，连同顶层回执 CSV 打成同名 ZIP，例如 `SI001-2026-12-11-01.zip`。若同一论文有同名的不同对象，在文件名前增加一层对象标识目录，避免覆盖。只包含许可允许向项目负责人交付的原件。将 ZIP 上传至[厦大 XML 收件](https://drive.google.com/drive/folders/102yERMupPQbJUm9s0uKYEcH4vVuqZ87O)，等上传完成后核对包名和大小。没有需交付的新原件时只交回执。

**提交 GitHub。** 将同一份 CSV 放入`collaboration/xmu-xml/si/results/`（首次提交时创建）。批次回执形如 `si/results/SI001-2026-12-11-01.csv`，试取回执形如 `si/results/SI-PILOT-2026-12-11-01.csv`。日期用实际日期，同批同日下一次提交将序号加一。从 `collaboration/xmu-xml/` 提交 SI 批次回执时，例如运行 `git add -- si/results/SI001-2026-12-11-01.csv`。用独立分支向 `main` 开 PR，写明认领 Issue、实际尝试论文数、取得附件数、ZIP 名称和上传状态。PR 中只提交 SI 回执；[receipt.py](receipt.py) 仅校验正文 XML。负责人按 CSV 复核包内文件数、字节数和 SHA-256，并在 PR 确认签收。[分支与 PR 操作示例](#将-csv-提交到-github-并签收)
