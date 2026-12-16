# Sluice

[sluice/](sluice/) 是 [heart-scalpel/sluice 的 2c8d21a](https://github.com/heart-scalpel/sluice/tree/2c8d21aaa8ad76fa0a5dbd5d0b786752030642bc) 源码快照，包含 `packages/sluice/pyproject.toml`、`packages/sluice/src/` 和根目录的 [MIT 许可证](sluice/LICENSE)。普通克隆就有全部运行代码、Alembic 迁移和 Redis Lua 脚本。

`uv.lock` 将 `sluice-gateway` 解析到这里。服务装配和业务扩展放在仓库自己的代码里，网关改动先在上游完成。

更新时用选定提交的这三项完整替换 `vendor/sluice/`，同步更新本页的提交链接和下方校验值。运行 `uv lock`、`make verify` 和 `make verify-sluice`。可以用 Git 直接核对源码目录，包含文件名、权限和内容。

```sh
git rev-parse HEAD:vendor/sluice/src
# b37cc7cef5261a460af7a3068d152894a4047c49
```
