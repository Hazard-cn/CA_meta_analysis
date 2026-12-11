# 厦大协作：补齐 1,852 篇论文的出版社全文 XML

请用你本人获准使用的厦大图书馆或出版商渠道，按 [DOI 下载清单](tasks.csv) 获取论文原生全文 XML。GitHub 用来领任务、提交逐篇回执。允许交付的全文另行私下移交。初次接手只需要这个目录和 Python 3.9 或以上版本，无需安装项目依赖。

**给 Codex 的第一条指令**

“读取本目录的 README 和 tasks.csv。先查已有认领和回执，从第一个未认领批次选 3 篇试取。逐篇核对题名、DOI 和正文，按本目录规则生成回执，把允许交付的 XML 放在仓库外。先告诉我试取结果和需要我本人完成的登录步骤，再接着处理该批。”

## 从哪里开始

2026 年 12 月 11 日的原始清单有 2,758 篇。前一轮取得出版社全文 905 篇，另有 1 篇只返回撤回通知，其余 1,852 篇当时返回 HTTP 403。本目录逐一与这 1,852 篇的开放渠道复查清单核对。部分论文已有从 PDF 转出的 XML 或作者稿，仍缺出版社原生 XML。厦大实际可取得的篇数以逐篇结果为准。

每行是一篇，`paper_id` 是固定文件名，`doi` 是主 DOI。三行另有 `alternate_doi`，来自之前的补查记录，只在同一行内尝试，须核对题名、期刊和年份。题名取自索引，14 行另附 `project_title_to_compare`，请同时核对原清单题名。有差异且身份不确定时记为 `needs_review`。

先做 `priority=tables` 的 621 篇，这些论文各有至少一张结构难以从 PDF 还原的表。其余 1,231 篇排在后面。按此顺序分成 B001 至 B038，每批最多 50 篇，最后一批 2 篇。认领时在[仓库 Issues](https://github.com/Hazard-cn/CA_meta_analysis/issues) 查批号，再查已合并的 `results/` 回执和[尚未合并的 PR](https://github.com/Hazard-cn/CA_meta_analysis/pulls)。为首个空闲批次建一个标题为 `[XMU XML] B001` 的 Issue，替换实际批号。接续已有批次时在原 Issue 留言，写明所接的编号范围。跳过已交付或他人正在处理的编号；重试失败项时引用上次回执。

## 怎样下载和判断

用清单 DOI 打开出版记录，先核对题名、期刊和年份。持有相应权限时，可用 Elsevier Article Retrieval API 的 `GET /content/article/doi/{doi}`，指定 `view=FULL` 和请求头 `Accept: text/xml`。API 密钥只在本人设备配置。具体文章与返回格式受机构和 API 权限限制。若试取全部被拒，先核实本机是否已获准使用该接口，再决定是否继续该批。遇到限流按服务返回的等待时间暂停。[接口说明](https://dev.elsevier.com/documentation/ArticleRetrievalAPI.wadl) · [权限和错误说明](https://dev.elsevier.com/tecdoc_article_access.html)

原文件按 `<paper_id>.xml` 命名，保留收到的原始字节、字符编码、表格和脚注，不转存、不重新排版。打开文件核对文章自身元数据的 DOI、题名和实际研究正文，尤其留意勘误、撤回通知和只有摘要的响应。表格不是每篇必有。HTTP 200、参考文献里的 DOI、PDF 转出的 GROBID/TEI、补充附件或网页另存为 XML 都不能单独作为成功依据。

## 每批交什么

**私下交原件。** 在仓库外建立独立批次目录，例如与仓库同级的 `xmu-private/B001/`。只把已核对、且许可允许向项目接收人交付的 XML 放在该目录顶层。其他文件移出这一批次目录。允许交付的原件连同本次回执放进同名 ZIP，例如 `B001-2026-12-11-01.zip`。使用与项目负责人的一对一渠道或双方已确认的限权空间发送。若授权仅限本机或校内使用，保留原件在允许的位置，回执记为 `local_only`。公开的 Issue、PR 和 Git 历史中只放任务编号、结果与回执。

**公开交一张回执。** 有合格原件的记录由 [receipt.py](receipt.py) 生成。`structured_xml` 表示原生 XML 有正文段落，`text_xml` 表示仅有连续的纯文本正文。两者都要先人工或逐篇对照核实文件身份和全文范围；工具只检查可识别的格式和文件一致性。程序可识别 Elsevier 全文响应和常见 JATS。遇到其他合法格式时，先记 `needs_review` 并交负责人复核。

其余**实际尝试过**的论文在私有批次目录建 `outcomes.csv`，UTF-8，表头固定为 `paper_id,status`。每行填清单中的真实编号和一个状态。无全文权限填 `no_access`，确认只有摘要、PDF 或其他替代格式填 `no_xml`，限流、超时或临时故障填 `retry`，身份或正文待核填 `needs_review`，交付受限填 `local_only`。同一篇在同一回执只列一次。未尝试的行留在任务清单即可。

在本目录运行以下命令。示例中的批号和日期换成实际值，同批同日第二次提交使用 `02`。每个回执使用独立的私有批次目录，只包含该次尝试。程序会创建 `results/`，并拒绝覆盖已有回执。

```sh
python receipt.py make ../../../xmu-private/B001 results/B001-2026-12-11-01.csv
python receipt.py check results/B001-2026-12-11-01.csv --xml-dir ../../../xmu-private/B001
```

回执列依次为 `paper_id,doi,status,returned_doi,bytes,sha256`。成功行记录 XML 自报的 DOI、原文件字节数和 SHA-256；其他行的后三列留空。部分完成也可提交，检查输出中的分母是整批篇数。没有成功原件时只交回执即可。

## 怎样提交与验收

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

在 GitHub 开 Pull Request，目标选 `Hazard-cn/CA_meta_analysis` 的 `main`。无直接推送权限时，在自己的 Fork 中按相同步骤提交分支，再向原仓库开 PR。PR 写清批号、认领 Issue、实际尝试和各状态篇数、原件是否已私下发送。公开回执勿附原文、下载链接、网络日志、账号、密钥、Cookie 或私人联系方式。

负责人收到原件后，在本目录对解包后的文件运行上面的 `check --xml-dir`。仅审核公开回执时可省略 `--xml-dir`，这只检查回执格式。成功行的文件集合、DOI、字节数和 SHA-256 全部匹配，且抽核题名及正文无误后，在 PR 回记实际收到的篇数。回执提交、原件签收分别记录。未尝试或待重试的编号留在认领 Issue，下一次用新的回执文件续交。
