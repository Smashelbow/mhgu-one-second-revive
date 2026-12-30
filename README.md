# MHGU one-second-revive

MHGU（Monster Hunter Generations Ultimate）Android 版 Recomp 的 Forge 插件：
把死亡倒地等待缩短为约 **1 秒**，并跳过猫车后的等待和起身动作，让猎人在猫车后**直接以站立姿态出现在营地、立刻可以自由行动**。

- 目标版本：MHGU **1.4.0**（Build ID `FB08F1D20FD1204F`）
- 插件接口：Forge **2.0.0**
- 平台：Android 版 MHGU Recomp（在 Android 1.2.1 环境实机验证通过）
- 本仓库不包含任何游戏文件、ROM 或密钥，需要自备正版游戏

## 功能

| 阶段 | 原版 | 使用本插件后 |
|---|---|---|
| 猎人死亡/倒地 | 600 帧的倒地等待与死亡镜头（约 10 秒） | 压到 60 帧，约 **1 秒**（60 fps 下） |
| 猫车回到营地 | 600 帧“醒来/不能行动”等待 + `0x0200:0x0000` 起身动作，约 10 秒 | 等待清零、不播起身动作，直接在营地以 `0x0001:0x0000` 站立，**立即恢复操作** |

保留了游戏原本的后果与流程：

- 猫车次数、任务失败判定、任务报酬扣除照常生效；
- HP / 红血恢复、营地出生点由游戏原复活逻辑完成；
- 只处理本地玩家（`player+0x13CC` bit0）；
- 远程玩家 / NPC、以及本地非猫车复活（复活模式 ≠ 3）不修改。

## 安装

1. 从 [Releases](https://github.com/Smashelbow/mhgu-one-second-revive/releases/latest) 下载 `mhgu-one-second-revive.zip`。
2. 通过 mod 管理器导入，或解压到游戏使用的 `mods` 目录。最终路径应为：

   ```
   mods/one-second-revive/romfs/nativeNX/plugins/one_second_revive.nro
   ```

   游戏只读取 `romfs/` 里的 NRO，仓库里的源码和文档不影响加载。
3. **完全关闭并重新打开游戏**（只回到标题不算重启）。
4. 使用其他 mod 时，请确保 `mods/load_order.txt` 中包含 `one-second-revive`，或通过 mod 管理器启用。

仓库根目录也可以直接作为 mod 文件夹使用（把它放在 `mods/one-second-revive/` 即可）。

## 实机验证与日志

已在 Android 手机上由用户实机验证：

- 第一步（死亡计时）：死亡动画确实约 1 秒就结束；
- 第二步（猫车跳过等待与起身）：成功，猫车后直接在营地可自由行动。

`log.txt` 中的预期关键行：

```text
[INFO] [one-second-revive] installed at <address>: 600-frame death timer -> 60 frames
[INFO] [one-second-revive] installed respawn hook at <address>: cart wake timer -> 0, action 0x200 -> standing
[INFO] [one-second-revive] death timer clamped to 60 frames
[INFO] [one-second-revive] cart wake skipped: timer ... -> 0, hold ... -> 0, act now 0001:0000, mode 0
```

最后一行 `act now 0001:0000` 表示猫车后的动作替换已生效。若没有生效：

- 确认新 NRO 已替换并完全重启；
- 查看是否出现 `unexpected death routine` / `unexpected respawn routine` / `forge_hook_create failed`；
- 把包含 `one-second-revive` 的日志行发到 Issue。

卸载：删除 `mods/one-second-revive` 文件夹（或停用该 mod）并重启游戏。

## 实现概要

只使用 Forge 2.0.0 的 3 个导入：`forge_mem_getMainTextAddr`、`forge_hook_create`、`forge_log`。
所有地址都按 `main_text + 偏移` 计算，并在安装 hook 前校验入口指令字；版本不匹配时拒绝安装并写日志。

| 用途 | main 文段偏移 | 运行时地址（基址 `0x00200000`） |
|---|---|---|
| 死亡/倒地 routine | `+0x2C3220` | `0x4C3220` |
| 复活 routine | `+0x2AD6FC` | `0x4AD6FC` |
| 设置动作 `set_action` | `+0x2831E0` | `0x4831E0` |

### 1. 死亡计时 600 → 60 帧

- Hook `main+0x2C3220`，先执行原函数（倒地、死亡镜头、阶段推进照旧），
  返回后对本地玩家把 `player+0x27A0` 的 float 计时从 `600.0f` 夹到 `60.0f`。
- 必须在原函数返回后钳制：阶段 0 期间原函数会把计时重写为 600。
- 只处理正的有限值（`60.0f < timer < +inf`，按 IEEE-754 位模式比较）。

### 2. 跳过猫车 wake 等待与起身动作

- Hook `main+0x2AD6FC`（5 参数，原样转发，含栈上第 5 参数）。
- **调用原函数前**记录是否为本地猫车：`player` 非空、`+0x13CC` bit0 为 1、
  且 `player+0x1470 == 3`（原函数返回时会把模式清 0）。
- 原函数完整执行，保留猫车计数、报酬扣除、HP 恢复、营地出生点等逻辑。
- 原函数返回后，仅对本地猫车：
  1. 调用 `set_action(player, 1, 0, 0)`，立刻切到站立动作 `0x0001:0x0000`；
  2. 写 `player+0x2B40 = 0`（原版猫车 wake timer，600 帧）；
  3. 写 `player+0x1464 = 0`（复活输入锁，原为 20 帧）。

相关字段：

| 偏移 | 类型 | 含义 |
|---|---|---|
| `player+0x13CC` | u32 | bit0 = 本地玩家 |
| `player+0x1470` | u32 | 复活入口模式；3 = 猫车 |
| `player+0x27A0` | f32 | 倒地/死亡计时（600 → 60） |
| `player+0x2B40` | f32 | 复活后的 wake/不可行动计时（猫车 600 → 0） |
| `player+0x1464` | f32 | 输入锁定（20 → 0） |
| `player+0x2506` / `+0x250A` | u16 | 当前动作 group / act；站立 `0x0001:0x0000`，醒来 `0x0200:0x0000` |

## 构建

需要 Python 3.10+，以及 ARM 交叉编译工具链：

- 首选 [Zig](https://ziglang.org/) 0.17.1（在本仓库测试所用版本）：
  确保 `zig` 在 `PATH` 中，或设置环境变量 `ZIG` 指向 `zig.exe`；
- 或者 `arm-none-eabi-gcc`（在 `PATH` 中，或用 `ARM_CC` 指定路径）。

```powershell
# 1. 生成 NRO（同时生成 build/one_second_revive.elf）
python build.py

# 2. 可选：离线模拟测试（Unicorn 执行编译后的 ARM 代码）
python -m pip install -r requirements-dev.txt
python test_emulation.py
```

- `build.py` 会写入 `romfs/nativeNX/plugins/one_second_revive.nro`。
- `test_emulation.py` 需要先运行 `build.py` 生成 `build/one_second_revive.elf`；
  当前代码为 **26/26** 项检查通过。
- 离线测试验证的是插件代码与补丁逻辑（两个 hook、本地/远程分支、计时清零、
  动作设置、返回值保持等），不能替代真机加载测试。

本次发布 NRO 信息：

- 大小：12,288 字节
- SHA-256：`212F8840E0B55C0AC377F0B31B33A4127C79C70450ECAEE621D5E8405842DD9A`

## 文件

```text
mhgu-one-second-revive/
├─ README.md
├─ build.py                        构建脚本（ELF → NRO）
├─ test_emulation.py               离线 Unicorn 模拟测试
├─ requirements-dev.txt
├─ src/
│  ├─ one_second_revive.c          插件源码
│  ├─ nro_start.S                  NRO 入口 / MOD0 头
│  ├─ nro.ld                       链接脚本
│  └─ exports.map                  导出符号
└─ romfs/nativeNX/plugins/
   └─ one_second_revive.nro        编译好的插件（游戏实际读取）
```

## 兼容性与已知限制

- 仅针对 **Android 版 MHGU 1.4.0 + Forge 2.0.0** 开发和验证。
  PC 版、其他游戏版本或真实 Forge 环境未测试；入口指令不匹配时插件会记录错误并且不安装。
- 联机：只修改本机玩家，远程玩家不受影响；但联机时的时间缩短/动画跳过是否会造成不同步未测试，
  建议在同意使用 mod 的联机房内使用。
- 只缩短了死亡倒地等待和猫车后的等待/起身动作；场景切换加载本身的时间未另行压缩。
- 本插件不改变猫车次数、任务奖励、HP 规则或任务失败条件。

## English

**MHGU one-second-revive** — a Forge 2.0.0 plugin for the Android MHGU Recomp (Monster Hunter Generations Ultimate 1.4.0).
It clamps the faint timer from 600 frames to 60 frames (~1 second), and after the original cart respawn returns it sets the standing action `0x0001:0x0000` and clears the wake timer (`player+0x2B40`) and input hold (`player+0x1464`). Cart count, rewards, HP restoration and quest rules are left to the game's original code.

Tested on Android by the user for both stages. No game files are included. Build with `python build.py` (Zig 0.17.1 or arm-none-eabi-gcc) and test with `python test_emulation.py` after installing `requirements-dev.txt`.
