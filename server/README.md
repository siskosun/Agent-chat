# 星环茶室服务端

补丁适用于 [siskosun/halo](https://github.com/siskosun/halo)。两个补丁按基线二选一，请勿叠加。普通客户端用户无需部署。

| 基线 | 补丁 | 用途 |
|---|---|---|
| dbbd741eb879e0c2a73d4e2d325c58b2a7716618 | teahouse-dbbd741-9dda914.patch | 重现 1.2.0 配套服务端源码 |
| ddb20d1e162c19fcd6bfdc1c547c305b63e200d6 | teahouse-on-ddb20d1.patch | 保留主线的 014 迁移 |

在 Agent-chat 根目录执行以下命令可在相邻目录准备第一种基线，需安装 Git、Node.js 和浏览器。测试仅使用隔离数据。

```powershell
git clone https://github.com/siskosun/halo.git ../teahouse-service
$patch = (Resolve-Path server/teahouse-dbbd741-9dda914.patch).Path
Set-Location ../teahouse-service
git switch --detach dbbd741eb879e0c2a73d4e2d325c58b2a7716618
git apply --check $patch
git apply $patch
npm ci
npm run typecheck
npm run build
node node_modules/tsx/dist/cli.mjs tests/duet.ts
```

补丁新增设备、互聊房间和限额表。正式环境沿用原站点的员工登录和 HTTPS 配置。客户端验证方法见[项目说明](../README.md)。
