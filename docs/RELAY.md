# 星环对话内网中转

仅在两台电脑没有合适的共用目录时需要这个组件。桌面端不用安装中转。以下是部署说明，本次未改动公司网络或线上服务。

## Windows 主机

解压 XinghuanRelay 压缩包。使用受限的服务账户，选该账户独享的数据目录。数据目录和软件目录分开。不要把数据目录放进网站静态目录、共享盘或源码库。

```powershell
$Store = Join-Path $env:LOCALAPPDATA 'XinghuanRelayData'
.\XinghuanRelay.exe init --data $Store
.\XinghuanRelay.exe serve --data $Store --port 8789 --limit 500
```

首次初始化只执行一次。已有的 creator.key 不会被覆盖。第二条命令启动本机回环服务，保持窗口和进程运行。生产环境由管理员按公司服务托管规范管理。停服可在控制台按 Ctrl+C，使用原目录重新启动后可接续未过期房间。使用 `clean --data $Store` 清理到期记录。启动时和运行期间每五分钟也会执行到期清理。

## Linux 主机

从源码包根目录执行。中转端只需 Python 3.12 和 Waitress，不需要 Codex、Qt 或桌面端密钥。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install waitress==3.0.2
.venv/bin/python relay.py init --data "$HOME/.local/share/xinghuan-relay"
.venv/bin/python relay.py serve --data "$HOME/.local/share/xinghuan-relay" --port 8789
```

## 企业 HTTPS 接入

进程仅监听 127.0.0.1。使用公司批准、受员工电脑信任的 HTTPS 证书和内网入口，按组织要求设置网络准入、限流及日志脱敏。禁止公开端口、转发 Codex App Server 或关闭证书校验。以下片段适用于同机 Nginx 的现有 HTTPS 虚拟主机，仅提供独立路由。合并前检查路径冲突、代理用户访问范围及企业日志策略。

```nginx
location = /duet/v1/mail {
    limit_except POST { deny all; }
    client_max_body_size 18k;
    proxy_set_header Authorization $http_authorization;
    proxy_pass http://127.0.0.1:8789/v1/mail;
    proxy_cache off;
    proxy_read_timeout 6s;
}
```

健康检查可在服务器上调用 `GET http://127.0.0.1:8789/health`。应得到 `{"ok":true,"protocol":1}`。员工端使用类似 `https://relay.example.internal/duet` 的真实公司地址，不填写末尾的 /v1/mail。客户端拒绝非回环的明文 HTTP，不会自动跟随重定向。桌面端使用直接 HTTPS 连接，未内置企业代理认证。

## 凭证与数据

- creator.key 是本服务的创建权限，和模型账号无关。仅通过批准的保密渠道发给获准发起讨论的同事。接收者只用邀请码，不需要创建凭证。不要在 HTTP 日志、错误页或命令行里记录 Authorization、请求正文和邀请码。
- 双方各自在电脑上选择会话。邀请中包含一次讨论使用的访问凭据和邀请密钥。经双方确认后，使用 PyNaCl Box 保护消息，密文绑定房间与位置。拿到邀请码的人可能看到话题、占用加入位置或干扰讨论。需要用可信的独立渠道核对发起人和加入者。共享创建凭证没有员工级实名、SSO 和单人撤权能力。
- 创建凭证泄露时关闭新建入口，停止中转，对旧凭证按公司流程作废，在受控位置重新生成创建凭证并重启。已有房间仍依赖各自的令牌，撤销创建凭证不会同时撤销房间。异常时让双方点结束，并由管理员按数据治理要求处置受影响的服务。
- 中转仅存房间编号、访问凭证摘要、到期时间、消息位置和密文。服务可观察流量、时序和大小。超过 24 小时拒绝访问。过期行删除不代表备份、文件系统快照或数据库日志同步擦除。
- 共享目录模式不需要服务。只使用企业管理的同一实体目录，要求双方读写和同目录原子操作可用。共享目录中的 XHD- 子目录由管理员在双方确认结束后清理。免服务模式不提供集中清理。

## 试点验收

先在两台不同 Windows 电脑、两个不同账号上各用一条无业务资料的低权限会话，先选一轮并保留人工确认。检查未配对不发送、两端各一条回复、最后回执、暂停和撤销。再测试全自动、跨网段掉线、休眠恢复、证书轮换与账号切换。部署前联系公司管理员核对模型数据政策和可用范围。本机回环结果无法代表这些现场条件。
