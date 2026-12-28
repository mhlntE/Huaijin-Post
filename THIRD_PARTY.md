# 第三方组件与许可

`hjpost` 静态链接以下组件。CMake 从所列 HTTPS 地址下载原始归档，按固定摘要校验后提取。

| 组件 | 原始归档 | 固定摘要 | 许可 |
|---|---|---|---|
| Lua 5.5.1 | [lua-5.5.1.tar.gz](https://www.lua.org/ftp/lua-5.5.1.tar.gz) | SHA-256 `1c4b4068d67061f2a2231ad2b5422e77acea1487ea9890f6320af614f4373dce` | MIT |
| SQLite 3.55.0 | [sqlite-amalgamation-3550000.zip](https://sqlite.org/2026/sqlite-amalgamation-3550000.zip) | SHA3-256 `d1ae05ff834bde94ce8d795034d3727ea12fae09711b96703539ba580b824214` | [公共领域声明](https://www.sqlite.org/copyright.html) |
| cJSON 1.7.19 | [cJSON-1.7.19.tar.gz](https://codeload.github.com/DaveGamble/cJSON/tar.gz/refs/tags/v1.7.19) | SHA-256 `7fa616e3046edfa7a28a32d5f9eacfd23f92900fe1f8ccd988c1662f30454562` | MIT |

联网配置成功后，归档保存在源码根下的 `.local/v2/deps/archives/`。离线新建构建目录时，先备齐这三份归档，再传入 `-DHJPOST_OFFLINE=ON`。CMake 仍会逐项校验。将归档复制到另一份源码树的同一相对目录可离线重编。运行时从程序同级的 `lua/` 加载 Lua 脚本。

## Cage Linux guest 的 musl 许可

Linux x86-64 的 `hjpost-cage-guest` 静态链接 musl 1.2.4，来自 Ubuntu 24.04 的 [`musl-dev_1.2.4-2_amd64.deb`](https://archive.ubuntu.com/ubuntu/pool/universe/m/musl/musl-dev_1.2.4-2_amd64.deb)，SHA-256 `4b451ecb6a0f8469883058cf22a807f3bd9cc16d115cc08b7efc35fe8eb44db2`。

完整版权和许可声明见 [musl-COPYRIGHT.txt](licenses/musl-COPYRIGHT.txt)，SHA-256 `f9bc4423732350eb0b3f7ed7e91d530298476f8fec0c6c427a1c04ade22655af`。文件逐字节来自 [musl 1.2.4 官方源归档](https://musl.libc.org/releases/musl-1.2.4.tar.gz)，归档 SHA-256 `7a35eae33d5372a7c0da1188de798726f68825513b7ae3ebe97aaaa52114f039`。

## Lua 和 cJSON 的 MIT 许可

Copyright © 1994–2026 Lua.org, PUC-Rio.

Copyright (c) 2009-2017 Dave Gamble and cJSON contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
