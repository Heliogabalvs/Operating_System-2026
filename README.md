# 操作系统模拟器（操作系统课程设计 · 202410982 陶子扬）

用 Python 3 在 Windows 上模拟实现一个简单操作系统：模拟磁盘、模拟内存、模拟处理机、调度器、消息机制、信号量与可视化界面。默认使用 tkinter 窗口界面，另保留了可选的终端界面（`--tui`）。只使用 Python 标准库，**不依赖网络、不需要安装第三方包**。

## 一、运行

双击 `run.bat`，或在项目目录执行：

```python
python run.py
```

可选参数：

```python
python run.py --delay 0.25          # 每块操作延时（秒）
python run.py --disk my_disk.img    # 指定模拟磁盘文件
python run.py --tui                 # 使用全屏终端界面
```

模拟磁盘默认保存在项目根目录的 `disk.img`。想清空磁盘重新开始：关闭程序后删除 `disk.img` 再启动即可。

## 二、界面与操作

默认界面是黑底荧光绿的 tkinter 窗口（终端风格），所有可见文字为英文。程序声明 DPI 感知，并按系统缩放比例等比例放大窗口、画布和字体（例如 125% 时按 1.25 倍渲染），文字不会再被 Windows 整窗拉伸而发虚。字体使用 Windows 自带的点阵字体 `Terminal`。

- 左侧「FILES」：显示文件名、字节数、占用盘块数、创建时间、是否在内存中；下方是 **NEW / DELETE / READ/RUN / WRITE** 按钮。
- 中间「SIMULATED DISK」：1024 个小格对应 1024 个盘块。深绿为元数据区，绿色系为不同文件的数据块，亮绿为交换区已用块，近黑色为空闲块。
- 右侧「CPU / TASK QUEUE」：显示处理机与调度器状态、任务队列，以及 **PAUSE SCHED / RESUME SCHED / PAUSE CPU / RESUME / ABORT TASK**。
- 右下「SIMULATED MEMORY」：16 个页框，显示每个页框属于哪个 PID、哪一页。
- 底部：左侧「CPU OUTPUT」显示处理机当前任务的文件内容，右侧「SYSTEM LOG」显示日志。

需要全屏终端界面时使用 `python run.py --tui`。

操作示例：

1. 点「NEW」，输入文件名和内容（内容长一点可以跨多个盘块）。
2. 选中文件点「READ/RUN」：文件按页面装入模拟内存，然后创建任务进入调度器，处理机逐块显示文件内容。
3. 文件超过 16 页时，观察模拟内存发生缺页、LRU 置换，以及交换区被占用。
4. 观察短作业优先：先点「PAUSE SCHED」，再依次读取几个大小不同的文件，然后点「RESUME SCHED」，日志会显示按作业大小选择的执行顺序。
5. 观察信号控制：任务运行中点「PAUSE CPU」/「RESUME」/「ABORT TASK」。

## 三、任务书要求对应实现

| 任务书要求 | 实现位置 |
|---|---|
| 模拟磁盘 M×N 文件（64B × 1024） | `os_sim/config.py`、`os_sim/disk.py` |
| 前部目录/位图、中部文件、尾部交换区 | 超级块 0、位图 1-2、目录 3-34、文件区 35-959、交换区 960-1023 |
| 链接分配 + 位图 | `DiskFileSystem.alloc_block`（位图）、`link_pack/_walk`（每块最后 4 字节存下一块号） |
| 目录存文件名、创建时间、盘块信息 | `ENTRY_FMT` 固定 64 字节 FCB，每块存一项 |
| 文件创建、删除、读取、写入 | `DiskFileSystem.create_file / delete_file / read_all / write_file` |
| 非阻塞 I/O | `os_sim/disk_io.py`：独立 I/O 线程 + 提交/回调模型 |
| 模拟内存 M×K（64B × 16 页） | `os_sim/memory.py` |
| 可变分配 + LRU 局部置换 | `MemoryManager._choose_frame / _evict / demand_page` |
| 换出的页写入交换区 | `_evict` 写入 960-1023 的交换块；换入时从交换区读回 |
| 处理机（进程/线程）+ 信号启停 | `os_sim/process.py` 的 `SimProcessor`（线程；暂停/继续/中止信号） |
| 调度器（线程）+ 短作业优先 | `SimScheduler`：按 `total_pages` 最小选择任务 |
| 任务队列 + 内存占用记录 | 读取文件装入内存后创建 `Task`，记录 PID、文件、总块数、剩余块数、页框数 |
| 处理机与调度器通信：消息机制 | `os_sim/ipc.py` 的 `MessageBus` / `Mailbox`；`NEW_TASK`、`RUN` 消息 |
| 处理机与调度器同步：信号量 | `SimScheduler.task_sem / done_sem`、`SimProcessor.run_sem` |
| 可视化 + 操作延时 | `os_sim/gui.py`；装入内存与处理机执行每块均延时 |

## 四、设计要点

### 1. 磁盘布局

```
块 0            超级块（魔数、块大小、区域边界等）
块 1-2          位图（1024 bit）
块 3-34         目录区（32 项，每项 64 字节 FCB）
块 35-959       文件数据区（925 块）
块 960-1023     交换区（64 块）
```

每个盘块 64 字节，前 60 字节是数据，最后 4 字节是下一个盘块号（`0xFFFFFFFF` 表示链尾）。空闲块用位图管理。

### 2. 可变分配 + LRU 局部置换

- 每个进程有一张页表，页框数不是固定的：内存空闲时按需多分；
- 进程缺页且无空闲页框时，只在**该进程自己的页**中按最近最少使用挑一页换出（局部置换）；
- 新进程一页都没有而从别的进程回收多出的页框时，按「超过 1 页的部分」回收，体现可变分配；
- 换出的页写入交换区，页表中记录交换槽号；再次访问时从交换区读回。

### 3. 处理机、调度器与同步

- 调度器线程维护就绪队列，按短作业优先（本次实现为非抢占：任务一旦交给处理机就运行到完成或中止）选择下一个任务；
- 处理机线程执行任务：逐页从模拟内存取数据，把文件内容发到界面，每块延时；
- 调度器通过 `RUN` 消息通知处理机，处理机通过 `done_sem` 信号量通知调度器完成，`run_sem` 控制处理机启动；
- 处理机的运行/停止用线程事件作为信号控制（Windows 下没有 POSIX 的 `SIGSTOP/SIGCONT`，用 `threading.Event` 表达暂停、继续、中止信号）。

### 4. 非阻塞 I/O

Windows 普通文件不支持 POSIX 的 `O_NONBLOCK` 语义，因此用「独立 I/O 线程 + 提交即返回 + 回调」实现非阻塞模型：`DiskIO.submit_read/submit_write` 立即返回，实际 `lseek/read/write` 在 I/O 线程完成，完成后回调置事件；界面线程不直接做磁盘读写。

## 五、测试

在项目目录执行：

```python
python -m unittest discover -s tests -v
```

测试覆盖：磁盘区域与位图布局、文件的创建/读取/链接/覆盖写/删除、非法文件名与重名、可变分配与局部 LRU 及交换区数据一致性、短作业优先顺序、文件保护。

GUI 冒烟测试：

```python
python tests/gui_smoke.py
```

## 六、目录结构

```
os-sim-202410982/
├── run.py                 入口
├── run.bat                Windows 双击启动
├── os_sim/
│   ├── config.py          参数与磁盘布局常量
│   ├── disk_io.py         非阻塞 I/O 封装
│   ├── disk.py            位图、目录、链接分配、文件操作
│   ├── memory.py          页框、页表、可变分配、局部 LRU、交换区
│   ├── ipc.py             消息总线与邮箱
│   ├── process.py         任务、调度器、处理机
│   ├── kernel.py          各部分组装与快照
│   ├── gui.py             tkinter 界面
│   └── main.py            命令行参数与启动
└── tests/
    ├── test_core.py       核心逻辑单元测试
    └── gui_smoke.py       界面冒烟测试
```
