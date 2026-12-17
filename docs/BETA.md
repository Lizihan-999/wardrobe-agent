# 买前拔草 · 受邀内测 2.1

2026-12-15，Codex 在 Windows 本地实施并验收。Antigravity 调用返回配额错误 429，未参与本轮代码修改或独立复核。

**目前可以在本机复验。真实微信用户还不能直接加入。** 本轮没有购买服务器、使用付费模型、上传体验版或向外部发送用户照片。保留原来的本地演示库和图片，内测从独立空库开始。支付、会员、公开上线和盈利验证留到后续。

## 六项交付和验收界线

| 阶段 | 已实现并在本地检查 | 开放前还要确认 |
|---|---|---|
| 1 账号和照片 | 环境隔离、邀请码、微信临时码换服务端会话、图片鉴权、退出和注销。两名模拟账号的档案、图片、衣橱、账本、规则、会话和反馈隔离 | 真实 AppID 所属主体和体验成员名额，两个微信账号在真机上交叉验收 |
| 2 鉴款和尺码 | 模型请求带上下装标杆、标签和用户偏好。识别尺码先预览，空值保留原值。裤装可改品类。到货发送原图和 1 至 2 张实拍。追问带历史和图片 | 已获授权的截图和试穿照，真实服务输出、费用和时延 |
| 3 首次体验 | 空衣橱可鉴款，缺证据给补图建议。未知风险不显示 0%。退货日期由用户按订单填写。部分上传失败保留成功项 | 首次引导、微信授权弹窗、相册、真机网络切换、图片显示及预览 |
| 4 再次使用 | 用户明确选择或填写的原因加入避雷本，后续鉴款可用。保存有用与否、购买和最终留退。分开统计复核和其他商品的再次鉴款 | 用实际回访数据判断效果。没有真实用户数据，不能声称已有稳定留存 |
| 5 费用和运行 | 并发、图片、输出和每日请求限制。用量计费、在途预留、超预算停止新调用。报表列出失败、剩余额度和磁盘空间 | 对照供应商明细，验证低配主机峰值、错误日志、容量和停服时长 |
| 6 部署和恢复 | 新目录生成体验版源码，独立启动后端。提供 systemd 和 Nginx 配置。加密快照在本机恢复通过，改动密文后拒绝恢复 | 生产域名、证书、微信后台、Linux 部署、异机存储、恢复演练和隐私披露 |

## 本地验收记录

本轮按独立场景计算 47 项。后端 38 项由原有 24 项、11 项内测流程、3 项构建和运行测试组成，另有 9 项小程序逻辑测试。pytest 主进程显示 28 项，其中 1 项是单独启动内测进程的入口。该入口包含 11 项，计算总数时不重复计入入口。

在项目根目录运行，首次使用请按 [README](../README.md) 安装依赖，使用相同的 Python 解释器。

```powershell
Set-Location backend
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = "1"
python -B -m pytest -p no:cacheprovider -q -s tests
Set-Location ..
node --test tests/miniprogram.test.js
```

- 实测 Python 3.14.0、FastAPI 0.168.1、SQLAlchemy 2.0.44、OpenAI Python 2.29.0、cryptography 46.0.3、Node 22.22.0。测试客户端有一条关于 Starlette 后续更换 HTTP 客户端的弃用提示。部署前在目标环境复跑。
- 微信开发者工具本机编译器 wcc 和 wcsc 分别检查 5 个 WXML 和 6 个 WXSS。源码另检查了 9 个 JS 和 9 个 JSON。打包时排除原项目的 project.private.config.json。生成的体验版也已通过模板和样式编译、9 个 JS 和 8 个 JSON 检查。Node 测试用桩替代 wx 接口。尚未在微信客户端执行。
- 合成图片经真实上传、转码、OpenAI SDK 序列化，再由本地 HTTP 测试响应接收。原款和两张实拍分别出现在请求中。同一用户同请求号并发提交只触发一次推理，改内容复用原请求号会报冲突。使用两个用户同时申请额度验证预留。单独用本机回环端口运行 Uvicorn 和报表命令，启动及退出使用临时库。
- 备份测试验证数据库完整性、图片内容一致、旧会话清空、禁止覆盖现有目录和篡改检测。仅验证本地恢复，尚未连接异机目标。

## 第一个花钱前的检查

先核对现有模型账号、可用 HTTPS 域名和服务器。先试模型再决定是否要租主机。内测服务默认上限为 30 个有效账号，免费邀请。真实模型测评先用同意上传的成人衣物素材，遮挡人脸、地址和订单号。请勿将密钥、用户照片或未脱敏输出放进仓库和聊天。

从 `backend` 运行以下命令。文件名为示例，应改成已确认的本地路径。默认仅检查文件存在和大小，不联网。使用本机安全环境变量设置 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，核价和授权后，才在所选命令末尾添加 `--send`。独立试测不需要微信凭据，不创建真实用户。临时库在进程结束后清除，单次试测最多 2 次外部请求，按配置预留上限 0.20 元，每次运行单独计算，**不会扣减内测服务的 10 元月度余额**。试测也需要核对服务商账单。

```text
python -m app.check_model bottom "清晰且标记合身行.png"
python -m app.check_model bottom "未选择行或模糊截图.png"
python -m app.check_model single "缺尺码和材质的截图.jpg" --note "通勤久坐"
python -m app.check_model arrival "原款.jpg" "试穿正面.jpg" "细节.jpg"
```

| 样本 | 人工验收标准 |
|---|---|
| 清晰尺码表 | 逐项与人工读取的尺码、腰围、臀围、裤长比对，单位为厘米 |
| 模糊或多行未选 | 提示标出目标行或补图，未识别的数值为空 |
| 商品信息不足 | 显示需要补的证据，不编造价格、面料或尺寸 |
| 原款与试穿 | 能指出两张实拍分别支持的变化，区分看得见的事实和推测 |

有错行、虚构数值、忽略实拍时先停止扩大范围，保存脱敏的问题说明。只通过接口测试无法判断推荐准确率。

2026-12-15 核对了 [百炼模型能力](https://help.aliyun.com/zh/model-studio/qwen3-7-flash)、[计费表](https://help.aliyun.com/zh/model-studio/model-pricing)和 [OpenAI 兼容接口](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)。默认按北京区 qwen3.7-flash 三档输入长度计价。使用工作空间对应的 HTTPS 地址。若服务、区域、阶梯或计费方式不同，先修改单价及分档逻辑再测。按 600 次、每次 8000 输入和 1000 输出 Token 的假设，模型部分约 1.44 元。10 元是应用预算，主机、域名、备份和其他费用另计。

## 单机内测部署

1. 在 [微信公众平台](https://mp.weixin.qq.com/)核实小程序主体、AppID、体验成员余量、类目、照片和相册相关隐私声明。核对 [AI 类目说明](https://docs.cloudbase.net/ai/release/algorithm-filing)、[备案条件](https://help.aliyun.com/zh/icp-filing/basic-icp-service/user-guide/prepare-and-check-the-domain-name) 和模型供应商对输入资料的处理方式。明确服务提供方、投诉和删除联系方式及保留期，并更新登录说明。以上账号状态尚未核实。
2. 复用可用的境内 Linux 主机，先用单进程。准备持久磁盘、HTTPS 域名、证书、异机加密备份位置。数据库和图片禁止配置为网站静态路径。仅代理对外服务，8000 端口绑定 127.0.0.1。
3. 建立无登录权限的专用账号及同名组 `wardrobe`。将后端代码放在 `/opt/wardrobe/backend`，服务账号只读，排除本地数据库、uploads、测试输出和任何实际 .env。用 `python3 -m venv /opt/wardrobe/venv` 创建环境，然后运行 `/opt/wardrobe/venv/bin/python -m pip install -r /opt/wardrobe/backend/requirements.txt`。在目标系统复跑测试。
4. 把 [配置模板](../backend/.env.beta.example) 复制到 `/etc/wardrobe/beta.env`，仅允许运维账号读取。凭据留在服务端。填入匹配的微信 AppID、AppSecret、随机长邀请码、模型工作空间地址、模型名和独立 API Key。关闭演示和种子数据。默认持久目录 `/var/lib/wardrobe` 中的 `beta.db` 与 `private/` 一起备份。不迁移演示库或测试身份。
5. 配置 [systemd 单元](../deploy/wardrobe.service) 到 `/etc/systemd/system/wardrobe.service`。服务检查环境和数据目录。保持一个 worker，同用户写入排队和模型并发限制依赖单进程。替换 [Nginx 示例](../deploy/wardrobe.nginx.conf) 中域名和证书路径后在 http 块内加载。登录有 IP 频率限制，共用出口的多人应错峰登录。执行以下检查，通过后才开放。

```bash
systemd-analyze verify /etc/systemd/system/wardrobe.service
systemctl daemon-reload
systemctl enable --now wardrobe
nginx -t && systemctl reload nginx
curl --fail https://wardrobe.example.com/api/health
curl -i https://wardrobe.example.com/api/profile
journalctl -u wardrobe --since today --no-pager
```

健康结果应为 `demo_mode=false` 并显示预期模型，未登录读取档案应为 401。确认旧版服务和静态 uploads 路由均未暴露。健康检查只表示进程能响应，未验证微信和模型凭据。异常时暂停邀请，关闭新模型请求可将月预算设为 0 后重启。回滚只使用与内测库兼容的内测版本，禁止将公网指向演示服务。

6. 微信后台配置同一域名的 request、uploadFile、downloadFile。在开发机项目根目录运行构建命令，替换成真实域名。输出必须是新目录。默认沿用项目 AppID，可用 `--appid` 指定核实后的 AppID。不要导入仍指向 127.0.0.1 的源码目录做真机验收。

```powershell
python deploy/build_beta.py https://wardrobe.example.com build/preview-01
```

导入新目录，保持合法域名和证书检查开启。构建只生成本地文件，上传体验版及添加成员另行安排。

## 运营、成本和恢复

服务账号用与服务一致的配置在 backend 目录执行 `python -m app.report`。例如管理员可执行以下一次性命令，密钥不出现在命令行。

```bash
systemd-run --wait --pipe --collect --uid=wardrobe --working-directory=/opt/wardrobe/backend --property=EnvironmentFile=/etc/wardrobe/beta.env /opt/wardrobe/venv/bin/python -m app.report
journalctl -u wardrobe --since today
df -h /var/lib/wardrobe
```

- 每天关注 401、429、5xx、超过 10 秒的请求、模型用量未知、孤立图片告警及剩余磁盘。低于 15% 空闲时停止扩大邀请，核查存储和备份。当前提供日志和本地汇总，尚未接入外部告警。
- 默认每人每日 25 次模型调用，最多并发 2 次，输出上限 2200 Token，图片上限每人 400 张，单张 10 MB、2500 万像素，转码后长边最多 1600。调用前按输入估算和输出上限预留，返回 usage 后按配置结算。北京时间自然月累计，失败和重试单独列入。网络中断无 usage 时保留预估金额，人工核对。应用估算有偏差，供应商侧也应配置可用的限额和告警。
- `current_month` 展示调用数、功能、状态、输入输出量、实测 Token 推算费用、未结算额和余额。分别看首次鉴款人数、复核单数、留退结果和有用反馈。每个会话保留一次最新评价。注销用户的消费只计匿名成本。账本金额由用户记录，不能当营收。
- `repeat_within_7d` 和 `repeat_within_30d` 分母只含从首次成功鉴款起已观察满相应天数的人。分子需要窗口内另一次单件或多款鉴定出现新候选首图。分母为 0 时比例为空。原图经统一处理后计算摘要，重复同图、同单到货复核、追问和演示数据不计。换图或裁图可能把同款当新款，应回访核实。
- 指定专人保管独立备份密钥。首次可用 `openssl rand -base64 32` 生成后安全保存，仅在备份或恢复进程通过 `BACKUP_KEY` 注入。备份密钥不得放入小程序、仓库、服务的 beta.env 或备份目标目录。单独验证异机挂载和可用容量，设置保留期及到期清理，告知用户后再收集资料。恢复需要额外磁盘空间容纳解密临时文件与恢复目录。

建议每天低峰备份，使用独立文件名。以下示例要求服务端管理员已经注入密钥并替换路径。停服期间禁止上传，命令失败也恢复服务。先在隔离目标机上演练恢复。

```bash
cd /opt/wardrobe/backend
umask 077
mountpoint -q /mnt/offsite || exit 1
snapshot="/mnt/offsite/wardrobe-$(date -u +%Y%m%dT%H%M%SZ).enc"
(
  set -e
  systemctl stop wardrobe
  trap 'systemctl start wardrobe' EXIT
  /opt/wardrobe/venv/bin/python -m app.backup backup /var/lib/wardrobe "$snapshot"
)
# 在目标机加载同一备份密钥，指定全新且不存在的目标目录
/opt/wardrobe/venv/bin/python -m app.backup restore "$snapshot" /srv/wardrobe-restore-check
```

工具使用 AES-256-GCM，校验完整性后才读取归档，核对 SQLite、文件路径及大小，排除旧会话。恢复演练后核对人数、记录、图片和本月用量。恢复到生产前，按注销记录处理快照之后的删除请求，核对供应商账单补足快照后费用，检查目录权限。保留原库直到新库复验完成。演练副本按保留策略清理。若发生在线文件删除失败，检查日志、权限及数据库与私有文件差异，只清理已核实的孤立文件。

## 真机放行条件

1. 两个账号分别登录并上传。甲的图片链接、会话号和单品号给乙，乙均不可读取或修改。甲退出后旧凭据失效，重登仍可回看。测试账号注销后检查旧凭据和相片。任一跨账号访问成功就停止内测。
2. 从空衣橱用裤装截图跑一遍。确认尺码预览、修改品类、留空和设置退货日期、追问、原图与两张试穿照、断网重试、留退、撤销、避雷和反馈。再次购买相近商品时核对建议是否正确使用过往经验。
3. 确认授权、模型、域名、预算、告警巡检和异机恢复后再邀请 5 至 10 人。按实际名额逐步扩大至约 30 人。至少观察完整 7 天和 30 天窗口，同时记录主动再次购物、建议是否有帮助及实际留退。先验证复用和愿付费意愿，再考虑收费。
