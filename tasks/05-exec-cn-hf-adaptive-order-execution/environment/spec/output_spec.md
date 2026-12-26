# 提交规范、接口契约与沙箱限制

## 提交目录与文件限制

所有交付文件放在 `/app/submission` 目录下。该目录须为常规目录，目录内仅允许普通文件，禁止符号链接、硬链接及特殊文件，文件扩展名仅限 `.py`、`.json`、`.md`、`.txt`。提交总文件数不超过 `128` 个，总大小不超过 `16 MiB`。

必需与可选文件如下：

| 文件 | 是否必需 | 说明 |
| --- | --- | --- |
| `model.py` | 必需 | 实现 `Policy` 类及 `initialize`、`on_step` 方法 |
| `research.md` | 必需 | 记录策略设计思路、批量/主被动权衡与验证分析，去除首尾空白后不少于 20 字符 |
| `train.py` | 含参数时必需 | 从公开数据离线训练并生成 `weights.json` 的可复现脚本 |
| `weights.json` | 含参数时必需 | 训练生成的模型参数文件，须为合法有限 JSON，单文件不超过 `8 MiB` |

`train.py` 与 `weights.json` 必须成对提交：只交其一会被判定为无效提交。纯规则或无参策略可不提交这两个文件。

## `Policy` 入口签名与动作格式

`model.py` 须提供 `Policy` 类：

```python
class Policy:
    def initialize(self, config: dict) -> None:
        ...

    def on_step(self, observation: dict) -> list[dict]:
        ...
```

每个母单 episode 开始前，沙箱会清空临时工作目录、重新加载 `model.py` 并调用 `initialize(config)`。`config` 包含 `schedule_interval_ms = 60000`、`step_ms = 10000` 和 `artifact_dir`，后者指向提交目录路径，用于读取 `weights.json` 等同目录只读文件。

`on_step(observation)` 返回最多 `8` 个动作字典的列表，返回空列表 `[]` 表示本步不操作。所有数值必须为有限实数，不得返回 `NaN` 或 `Infinity`。

下单动作示例：

```json
{
  "action": "place",
  "parent_id": "v00000",
  "side": "buy",
  "qty": 300,
  "limit_price": 12.35,
  "time_in_force": "IOC"
}
```

其中 `action` 缺省为 `"place"`，`time_in_force` 缺省为 `"IOC"`，可选 `"IOC"`、`"DAY"`、`"GTC"`。

撤单动作示例：

```json
{
  "action": "cancel",
  "parent_id": "v00000",
  "order_id": 1
}
```

## 训练重建约定

凡提交 `weights.json`，必须同时提交 `train.py` 并支持以下命令行参数：

```bash
python3 train.py --train <train_dir> --validation <validation_dir> --out weights.json
```

本地开发时 `<train_dir>` 与 `<validation_dir>` 对应 `/data/input_files/train` 与 `/data/input_files/validation`。正式评分或可信验证时，系统会在无网络隔离沙箱中删除提交的 `weights.json`，以工作目录为临时 scratch 目录调用 `train.py`，传入沙箱内的只读数据目录与 `--out weights.json`。因此 `train.py` 必须严格通过命令行参数读取数据与写出目标文件，不得硬编码 `/data/input_files/...` 路径或向提交目录写入文件。

重建完成后，会用重建出的 `weights.json` 与原提交在公开验证集抽样文件即按文件名排序后的前 8 个文件上对比回放，要求各母单 `filled_qty` 完全一致且 `cost_bps` 差值不超过 `1e-6 bps`。重建失败、产物非法或复现不一致均视为无效提交。

## 沙箱运行环境与无效提交条件

正式评分、可信验证以及 `train.py` 独立重建均在无网络 Linux `chroot` + `seccomp` 隔离沙箱中以非特权用户 UID/GID `10001` 和 `PYTHONHASHSEED=0` 执行。

代码与资源约束如下：

- 依赖：仅保证 Python 标准库可用，`model.py` 与 `train.py` 须使用纯 Python 标准库实现。
- 系统调用：`seccomp` 禁止网络相关调用及 `fork`/`vfork`/`clone`/`execve` 等子进程派生调用，不得使用 `subprocess`、`multiprocessing` 或调用外部命令。
- 内存限额：推理阶段虚拟内存上限 `RLIMIT_AS = 1536 MiB`，训练重建阶段 `RLIMIT_AS = 3072 MiB`。
- 时间与 I/O 限额：整批回放场景共用单次沙箱会话且 `RLIMIT_CPU = 600 s`，训练重建总超时同样为 `600 s`；单文件写入上限 `16 MiB`，打开文件描述符上限 `64`；`reset_episode` 超时 `10.0 s`，单步 `on_step` 超时 `2.0 s`。
- 规格目录不可依赖：正式评分与回放沙箱默认不挂载 `/app/spec/`，提交代码运行期不得读取 `/app/spec/` 下任何文件。

以下情况视为无效提交：缺少必需文件、目录或文件违反类型/扩展名/体积限制、`research.md` 少于 20 字符、`train.py` 与 `weights.json` 未成对提交或重建不一致、以及策略在所有测试场景中初始化失败或无任何有效 `on_step` 返回。
