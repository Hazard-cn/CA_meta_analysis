# 厦大补充材料（SI）协作

请用本人获准使用的厦大机构访问方式和 Elsevier API Key，先验证一篇已知有 Excel 附件的论文，再按[待查 DOI 清单](tasks.csv)补查出版社托管的研究附件。正文 XML 和 SI 分别领批、分别交回执。两项任务都使用同一个[厦大 XML 收件夹](https://drive.google.com/drive/folders/102yERMupPQbJUm9s0uKYEcH4vVuqZ87O)。

## 第一步：用一份已知 Excel 验证厦大权限

测试论文为 `CA001384`，项目编号 `S66bb539d4a0e193c`，DOI 为 `10.1016/j.fcr.2017.11.011`。在可识别厦大身份的网络环境下，用自己的 Key 通过请求头 `X-ELS-APIKey` 请求以下目录。不要把密钥写进仓库、回执或网址。

```http
GET https://api.elsevier.com/content/object/doi/10.1016/j.fcr.2017.11.011?view=META
```

在目录中找到 `mmc1.xlsx` 后，沿该条目返回的对象链接取实际 Excel 文件。核对文件能作为工作簿打开，并记录**目录和附件各自的 HTTP 状态**。项目已有原件名为 `1-s2.0-S0378429017312601-mmc1.xlsx`，共 **165872 字节**，SHA-256 为 `591680823bc0f8157898a76557165b09305ab6ddaa89f6eb4f89bb55b8801147`。目录可列、对象可取且指纹一致时，提交一张 `SI-PILOT` 回执即可，已有原件无需重复上传。若文件可读但指纹不同，记为 `needs_review`，保留版本差异供复核。

这篇在人大查附件目录曾返回 403，但出版社公开链接能下载该 Excel。只从公开链接下载成功，应注明 `publisher_public`，厦大目录权限仍待验证。另一篇 `CA001290`（DOI `10.1016/j.apsoil.2016.01.017`）此前用人大 Key 列出了两个 PDF 和一个 Excel，取回的 Excel 与本地原件指纹一致，可供排查流程时对照。厦大试取成功只确认该篇本次请求。若试取未通过，先交试取回执并核对机构/API 授权，等查明情况再启动批量请求。[Elsevier 对象接口](https://dev.elsevier.com/documentation/ObjectRetrievalAPI.wadl) · [API 授权说明](https://dev.elsevier.com/api_key_settings.html) · [厦大 ScienceDirect 说明](https://library.xmu.edu.cn/info/5231/13543062.htm)

## 第二步：按批查缺少研究附件的论文

2026 年 12 月 11 日的全库清单共 2,758 篇。以**附件目录 HTTP 403**为筛选条件得 1,852 篇，逐篇对照归档文件后排除已有实质附件的 161 篇，留下 **1,691 篇**。本清单按发布时的归档状态冻结，已排除刚补到 Word 附件的 DOI `10.1016/j.still.2019.05.006`。其中 10 篇仅存数据共享声明，仍须查找研究附件。人大已有可读附件目录的论文全部排除，包括此前核查过的 626 篇。这 626 篇中已定位可读的 KML 坐标文件由原任务处理。试取论文也单独登记。外部仓储的受限数据沿仓储自己的申请流程处理。

清单一行一篇，按 `SI001` 至 `SI034` 分批，每批最多 50 篇。优先查原文提到具体补表号的 8 篇，再查出现补充材料章节的 26 篇；`未标注` 表示原文提示清单没有该标记。开始前在[仓库 Issues](https://github.com/Hazard-cn/CA_meta_analysis/issues) 和[现有 PR](https://github.com/Hazard-cn/CA_meta_analysis/pulls) 搜索批号，用 `[XMU SI] SI001` 这样的标题认领。接续同批时先查已经提交的 SI 回执。

每篇先按 DOI 查 `view=META`，核实题名或文章标识，再按目录逐项取研究附件。保留作者或出版社提供的原始文件名和字节，包括 Excel、CSV、Word、PDF、ZIP 等。确认文件格式和实际内容，例如 Excel 应能打开，PDF 应以 PDF 阅读器打开。登录页面、错误响应和只有元数据的响应不能记为原件。目录完整且仅有期刊标识、排版图片或共享声明时，记为未列研究附件。目录被拒、附件下载被拒和暂时限流分别记录。原文或出版社给出了明确公开链接时可另行尝试，保留实际取得途径。429 或临时故障按服务提示稍后重试。

## 第三步：交 SI 原件和回执

**回执。** 复制[SI 回执模板](receipt-template.csv)，按 UTF-8 CSV 填写。每个研究附件一行，同篇有多个附件就重复填写 `paper_id` 和 DOI。没有取得附件也要为实际尝试的论文留行。按论文计数时按 `paper_id` 去重。只交实际尝试过的行。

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

**提交 GitHub。** 将同一份 CSV 放入本目录下的 `results/`（首次提交时创建）。批次回执形如 `results/SI001-2026-12-11-01.csv`，试取回执形如 `results/SI-PILOT-2026-12-11-01.csv`。日期用实际日期，同批同日下一次提交将序号加一。用独立分支向 `main` 开 PR，写明认领 Issue、实际尝试论文数、取得附件数、ZIP 名称和上传状态。PR 中只提交 SI 回执；上一级的 `receipt.py` 仅校验正文 XML。负责人按 CSV 复核包内文件数、字节数和 SHA-256，并在 PR 确认签收。[分支和 PR 操作示例](../README.md)
