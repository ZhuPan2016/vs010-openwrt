# Unicom VS010 OpenWrt（IPQ5018 + NSS 加速）

联通 VS010（AX3000，IPQ5018 + QCN6102/QCN6122 5G + QCA8337）的 OpenWrt 固件构建仓库。
固件由 GitHub Actions 编译，基于 [`kuncy7/openwrt-nss-edma`](https://github.com/kuncy7/openwrt-nss-edma)
（分支 `c3po-tag-8021q`，OpenWrt main + IPQ5018 NSS 加速 + Ruijie RG-MA3063 支持），
本仓库只追加 VS010 的板级支持补丁（`patches/0001-qualcommax-ipq50xx-add-unicom-vs010.patch`）。

## 1. 硬件与实测数据（来自原厂系统 192.168.2.234 的 telnet 探测）

| 部件 | 型号 |
|---|---|
| SoC | Qualcomm IPQ5018（双核 A53 1 GHz，256 MB RAM，设备树 `qcom,ipq5018-mp02.1`，machid 0x408） |
| 2.4G | IPQ5018 内置，board data `IPQ5018/WIFI_FW/bdwlan.b10`（stock board-id 0x10） |
| 5G | QCN6102 / QCN6122（`qcn6122` 固件目录，SDK 里同族），board data `qcn6122/bdwlan.b60`（board-id 0x60） |
| 交换 | QCA8337（mdio1 @ 0x90000，复位 GPIO26，CPU 口 = port 6 SGMII → GMAC1） |
| 闪存 | GigaDevice F50D1G41LB 128 MB SPI-NAND（页 2048，擦除块 128 KiB，OOB 64） |
| 串口 | ttyMSM0 @ 0x78af000（blsp1_uart1），GPIO28 RX / GPIO29 TX，115200 |

原厂系统：Linux 4.4.60 QSDK，OpenWrt 风格 rootfs，telnet root 无密码。

### 分区表（SMEM，`/proc/mtd`，共 0x7d40000 = 125.25 MiB）

| mtd | 名称 | 偏移 | 大小 | 说明 |
|---|---|---|---|---|
| mtd0 | 0:SBL1 | 0x0 | 512K | |
| mtd1 | 0:MIBIB | 0x80000 | 512K | |
| mtd2 | 0:BOOTCONFIG | 0x100000 | 256K | A/B 槽位选择（bank 0） |
| mtd3 | 0:BOOTCONFIG1 | 0x140000 | 256K | A/B 槽位选择（bank 1） |
| mtd4/5 | 0:QSEE / _1 | 0x180000 / 0x280000 | 1M ×2 | |
| mtd6/7 | 0:DEVCFG / _1 | 0x380000 / 0x3c0000 | 256K ×2 | |
| mtd8/9 | 0:CDT / _1 | 0x400000 / 0x440000 | 256K ×2 | |
| mtd10 | 0:APPSBLENV | 0x480000 | 512K | U-Boot 环境（stock 里 ethaddr 是占位符 00:11:22:33:44:55） |
| mtd11/12 | 0:APPSBL / _1 | 0x500000 / 0x640000 | 1.25M ×2 | bootipq |
| mtd13 | **0:ART** | 0x780000 | 1M | **整机唯一的 Wi-Fi 校准数据，丢了 5G 就废了** |
| mtd14 | 0:TRAINING | 0x880000 | 512K | |
| mtd15 | rootfs_1 | 0x900000 | 40.25M | 备用 UBI 槽（stock 也有有效 UBI） |
| mtd16 | rootfs | 0x3140000 | 40.25M | 当前运行的 stock UBI 槽 |
| mtd17 | plugins | 0x5980000 | 35.75M | stock 插件 UBI（OpenWrt 不用） |

### 0:ART（mtd13）内容

| ART 偏移 | 内容 |
|---|---|
| 0x0000 | MAC 表：`+0x0` = GMAC0/GE PHY（eth0），`+0x6` = GMAC1/交换机 trunk（eth1），`+0xc`、`+0x12` 备用 |
| 0x1000 | 2.4G 校准数据（0x20000 = 128 KiB） |
| 0x26800 | 5G 校准数据（QCN6122，0x20000 = 128 KiB） |

- 本机实测 MAC：eth1 `d8:3d:cc:00:a1:39`（ART+6），eth0 `d8:3d:cc:00:a1:3a`（ART+0），
  wifi0 `…:a1:3d`（= ART+6 加 4），wifi1 `…:a1:3e`（= ART+6 加 5）。
- 两份校准数据本身在偏移 0xe 处就带着正确的射频 MAC，OpenWrt 的 caldata 脚本只是再按上面的规律 patch 一次。
- 两份校准数据在 0x45c 处都有 `03 00 00 00…`（QSDK 2.5 时代旧格式；WLAN.HK.2.7 固件要求清 0，
  与仓库里 RG-MA3063 / CR8816 的处理一致），`11-ath11k-caldata` 里做了 `caldata_patch_data "0000" 0x45c 0xa`。
  如果 5G 起不来，先怀疑这一行，见“调试”一节。

### 网口（来自 stock `/etc/config/network` 的 VLAN 表）

| 面板 | 控制器 | 说明 |
|---|---|---|
| WAN | QCA8337 port 2（PHY 1） | stock vlan 102，`eth1.102` |
| LAN1 | QCA8337 port 3（PHY 2） | stock vlan 103，`eth1.103` |
| LAN2 | QCA8337 port 4（PHY 3） | stock vlan 104，`eth1.104` |
| LAN3 | IPQ5018 内置 GE PHY（GMAC0，PHY 7） | stock 里 `eth0` 直接在 br-lan |

DSA 下 `wan / lan1 / lan2` 挂在 QCA8337 → `gmac1`（eth1），`lan3` 是 `gmac0` 独立网口。
面板丝印与 LAN1/LAN2/LAN3 的对应关系未在硬件上逐一核对，若发现顺序不对，只改 `ipq5018-vs010.dts`
里 `port@3` / `port@4` 的 `label` 或 `gmac0` 的 `label` 即可（纯命名问题）。

### GPIO / LED / 按键

| 功能 | GPIO | 极性 |
|---|---|---|
| reset 键（KEY_RESTART） | 32 | 低有效 |
| wps 键（KEY_WPS_BUTTON） | 34 | 低有效 |
| LED `led-blink-pwr`（电源/状态） | 31 | 低有效 |
| LED `led-blink-mesh`（状态/升级） | 33 | 低有效 |
| GE PHY 中断 / 复位 | 25 / 26 | — |
| 交换机 mdio | 36 MDC / 37 MDIO | — |

原厂 DTS 没写 LED 颜色，这里按绿色处理（仅影响 `/sys/class/leds` 名字）。

## 2. 目录结构

```
.github/workflows/build.yml    GitHub Actions：合入补丁 → 编译 → 发布 Release
patches/0001-...patch          针对 upstream 固定 commit 的 VS010 补丁
config/vs010.config            本机 .config 片段（256m 档 + LuCI + initramfs）
board/                         Wi-Fi board data（bdwlan.b10 / bdwlan.b60 原文件、
                               bdencoder 生成的 board-unicom_vs010.*、重打包脚本）
tools/backup_stock.py          原厂全分区备份（telnet + nc，仅读）
tools/flash_from_stock.py      在原厂系统里把镜像写到备用槽并切换启动槽
tools/vs010_telnet.py          telnet 小工具
```

## 3. 第一步：备份原厂系统（务必先做）

```sh
cd tools
python backup_stock.py --host 192.168.2.234 --pc-ip <本机在 192.168.2.x 的地址> \
    --out ../backup/stock-full
```

- 逐个读取 mtd0…mtd17 全部 18 个原始分区（共约 125 MiB，约 1 分钟），在本机算 md5，
  并让路由器自己 `md5sum /dev/mtdX` 做交叉校验，全部 OK 才写 `manifest.json`（`ok: true`）。
- 全程只读，不写闪存。PC 需要与路由器 LAN 互通（同一网段），防火墙放行 TCP 15551。
- `backup/stock-full/mtd13_0_ART.bin` 就是 0:ART，单独再拷一份到网盘/U 盘。
- 没做完整备份之前不要刷机。

## 4. 固件构建（GitHub Actions）

推送本仓库到 GitHub 后，`Build VS010 OpenWrt` workflow 自动运行（也可 Actions 页面手动 `Run workflow`）：

1. 检出 `kuncy7/openwrt-nss-edma` 固定 commit（见 `build.yml` 的 `UPSTREAM_REF`）
2. `git apply` VS010 补丁 + 拷入 `board/board-unicom_vs010.*`
3. feeds update/install，`.config = upstream common.config + config/vs010.config`，`make defconfig`
4. `make download`（3 次重试）→ `make -j$(nproc)`（首次约 2–3 小时）
5. 产物放到 Release（tag `vs010-YYYY.MM.DD-<run>`）与 workflow artifact：

| 文件 | 用途 |
|---|---|
| `openwrt-qualcommax-ipq50xx-unicom_vs010-squashfs-sysupgrade.bin` | 正式系统（sysupgrade 用，也用于从 initramfs 安装） |
| `openwrt-qualcommax-ipq50xx-unicom_vs010-initramfs-factory.ubi` | 只跑在内存里的诊断/安装用镜像 |
| `openwrt-qualcommax-ipq50xx-unicom_vs010-squashfs-factory.ubi` | 完整 UBI（kernel + rootfs + rootfs_data），可直接写进 rootfs 槽 |

`board/` 里的两个 `board-unicom_vs010.*` 已由 stock 的 `bdwlan.b10`（2.4G）和 `qcn6122/bdwlan.b60`（5G）
用 Qualcomm `ath11k-bdencoder` 生成（variant 名 `Unicom-VS010`，与 DTS 里
`qcom,ath11k-calibration-variant` 一致）；`board/make_board_bins.sh` 可重新生成。

> 说明：board data 是“按机型”的板级参数，而 0:ART 里的校准数据是“按单机”的，两者不是一回事。
> 固件只带 board data；校准数据刷机时从本机 0:ART 现场读取（`11-ath11k-caldata`），刷机过程不擦写 mtd13。

## 5. 第二步：刷机（用户操作）

原厂有 A/B 两个 rootfs 槽：`/proc/boot_info/rootfs/primaryboot`（1=当前 `rootfs`，0=`rootfs_1`），
`/proc/boot_info/rootfs/upgradepartition` 给出**当前未使用的槽**。`tools/flash_from_stock.py` 只写备用槽，
再翻转 `primaryboot`，正在运行的 stock（rootfs 槽）完全不动，作为退路保留。

### 5.1 推荐流程：先跑 initramfs，确认 Wi-Fi 正常后再装正式系统

```sh
# 1) 把 initramfs 镜像写进备用槽 rootfs_1（/dev/mtd15）并切换启动槽、重启
python tools/flash_from_stock.py --image openwrt-qualcommax-ipq50xx-unicom_vs010-initramfs-factory.ubi --confirm

# 2) 1~2 分钟后路由器以内存系统启动：改本机 IP 为 192.168.2.100/24，访问 192.168.2.1（或 ssh root@192.168.2.1）
#    验证：logread -e ath11k   应有 wifi0 / wifi1 两个 radio；iw dev / wifi status；扫到 SSID VS010、VS010-5G
#    注意：initramfs 是内存系统，重启即丢；这一步只验证，不改闪存布局

# 3) 在 initramfs 里执行正式安装（把 sysupgrade.bin 传到 /tmp 后）
sysupgrade -n /tmp/openwrt-qualcommax-ipq50xx-unicom_vs010-squashfs-sysupgrade.bin
```

`sysupgrade` 会用 `platform.sh` 里 VS010 的分支：自动识别当前启动的 UBI 分区名（`rootfs` 或 `rootfs_1`），
原地重写该槽的 UBI（kernel + rootfs + rootfs_data 三个卷），重启后就是正式系统。
之后在线升级也走同一条路径（LuCI 上传 sysupgrade.bin 或 `sysupgrade` 命令）。

### 5.2 直接刷正式系统（跳过 initramfs）

```sh
python tools/flash_from_stock.py --image openwrt-qualcommax-ipq50xx-unicom_vs010-squashfs-factory.ubi --confirm
```

镜像合法时同样安全（仍旧只写备用槽）。但 OpenWrt 第一次启动若因为板级问题起不来网络，只能靠串口救，
所以更推荐 5.1。干跑（不加 `--confirm`）会打印计划写入的 mtd 和目标槽，便于核对。

### 5.3 首次启动默认值

- 管理地址 `http://192.168.2.1`（避开上游宽带 192.168.1.1；LuCI 已内置，中文界面），主机名 `VS010`，时区 CST-8
- SSH：`ssh root@192.168.2.1`，首次为空密码，**请立刻在 LuCI/`passwd` 设密码**
- Wi-Fi 已默认开启（`/etc/uci-defaults/99-vs010-wifi`）：`VS010` / `VS010-5G`，WPA2 密码 `vs010openwrt`，国家码 CN
- 刷完后查看 Wi-Fi 是否正常：

```sh
logread -e ath11k | grep -E "chip_id|board_id|variant|firmware"   # 两个 radio 都应 probe 成功
iw dev                                                              # 应有 phy0-ap0 / phy1-ap0
iw phy phy0 info | head -5; iw phy phy1 info | head -5
cat /sys/class/ieee80211/phy0/macaddress   # 应为 …:a1:3d，phy1 为 …:a1:3e
logread -e nss                                                     # 末尾应出现 NSS wired plane + ECM up
```

## 6. 回退 / 救砖

- **退路 1**：stock 仍完整躺在另一个槽（`rootfs`，mtd16）。OpenWrt 能启动时，用完整备份把 stock 写回**备用槽**
  （`ubiformat /dev/mtd16 -y -f backup/stock-full/mtd16_rootfs.bin` 等），把启动槽切回去需要改 BOOTCONFIG，
  最稳妥是等下一次进 stock……（详见串口方式）。
- **退路 2（串口，最终保障）**：焊出 GND / TX(GPIO28) / RX(GPIO29)，115200 8N1。开机进 U-Boot 后可用
  `setenv ipaddr 10.1.1.1; setenv serverip 10.1.1.2; tftpboot 0x44000000 initramfs.itb; bootm` 从 TFTP 启动
  initramfs（或 `flash rootfs_1 …` 重写槽），再按第 5 节安装。
- **最坏情况**：所有分区备份都在（`manifest.json` 全 OK），可按分区用 `ubiformat`/U-Boot 恢复原厂系统；
  0:ART 若被误擦，5G 校准数据无法凭固件补回（只剩 2.4G 可用）。

## 7. 调试与可调项

- **5G 起不来**：先去掉 `11-ath11k-caldata` 里 5G 分支的 `caldata_patch_data "0000" 0x45c 0xa` 对比；
  若 `logread -e ath11k` 出现 `board_id` / `variant` 不匹配，检查 `board-unicom_vs010.qcn6122` 的 variant 名
  与 DTS 是否一致。
- **校验 5G 校准数据**：`mtd13` 的 0x26800 与 mtd15/16 的 UBI 无关；升级只动 kernel/rootfs/rootfs_data 三个卷。
- **网口顺序**：DTS 里 `port@2=wan`、`port@3=lan1`、`port@4=lan2`、`gmac0=lan3`，可自由换 `label`。
- **NSS 固件线**：256 MB 机器用 12.2-156（见 `config/vs010.config`），与 upstream 256m 组一致；
  `uci set nss.general.firmware='12.5'; uci commit nss; reboot` 可切换（镜像里两条固件都带）。
- **上游固定版本**：换 `UPSTREAM_REF` 后需重新 `git apply` 验证补丁并重新生成 `board/`（一般不需要）。
