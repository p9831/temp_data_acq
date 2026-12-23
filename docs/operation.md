# 冬季 P1 快门版

协议编号 `winter_p1_v2`，量表为 `winter_p1_scale_v1`。固定机位连续换人，只在快门触发后保存温度源帧。

## 启动

按 [README](../README.md) 安装并配置有线网卡。激活虚拟环境后，在项目目录运行 `python -m acq`，点击「连接相机」。默认相机 IP 为 `192.168.1.123`，用户名和密码均为 `admin`。改过的设置可用 `--host`、`--user` 和 `ACQ_CAMERA_PASSWORD` 覆盖。

正式登记使用研究团队确认、向受试者出示的研究参与说明。参照 [approved_consent.example.json](../approved_consent.example.json)，将说明版本写入 `version`，已确认的全文写入 `text`，另存为项目根目录的 `approved_consent.json`。程序启动时读取该文件。用 `--p1-consent 文件路径` 可指定其他位置。连接相机和检查预览无需准备这份说明，模拟模式使用内置说明。

## 现场操作

1. 连接相机，确认实时预览、对焦和温度标定。实填地点、布置距离、环境读数、基本资料和衣物。拍摄距离作为现场记录，相机测温距离在相机配置中单独设置。
2. 生成或填写匿名编号，依据已确认的说明记录参与同意及共享范围。共享默认「未询问或未决定」。按「登记并开始本位」。返访输入原编号，程序依次建 `V02`、`V03`。
3. 观察实时预览，在姿态到位时点左侧大按钮或按 **1 正面、2 受试者向左、3 受试者向右**。方向按受试者自身的左手／右手判定，面对面时与操作员方向相反。快门旁可选单张或连拍 3 张，默认 3 张。输入栏、下拉框和长按重复事件受保护。每组完成会显示实际成功张数和失败原因。少拍的方向可保持为空，也可再触发一组补拍。
4. 按 TSV、TCV、TPV 顺序记录回答，点「提交本轮」。第一次有有效 TSV 的提交时刻就是分析锚点。缺答可明确选择。更正窗口会保留首次有效锚点，并记录更正时间和版本。快门在提交前后始终可用。
5. 点击「完成并下一位」。程序保存资料并按图像 ID 更新根目录总表。窗口保留刚完成场次摘要，下一位的匿名号、资料、问卷、服装和授权清空。地点、距离、相机和仪表说明随连续采集沿用。CSV 被 Excel 占用时关闭 Excel，再点击完成重试。选择中止会保留已拍照片；无问卷时 CSV 的问卷 ID、标签、时间和时间差为空。

当前共享选项只做授权记录，程序不执行远程发布。共享编码为 `project_only`、`request`、`public`、`undecided`。只有操作员在登记时明确选择的范围才会随该场保存。

## 保存和时间语义

- `WinterP1/samples.csv` 是唯一项目级分析总表，以 UTF-8 BOM 保存。每个到访目录有 `visit.json`、一个 `raw_ad.npz` 和平铺照片对。图像文件名包含到访号、源帧接收的本地日期时间（毫秒）、姿态、组号、组内序号。原始 AD 按 `image_id` 取出。
- TIFF 保存源温度矩阵（Float32、摄氏度）。PNG 从**同一矩阵**按 `round(255 × clip((T−20)/20,0,1))` 生成灰度，尺寸和坐标与 TIFF 逐像素一致。实时预览单独走相机视频解码。程序检查视频尺寸、连接、接收时差与帧龄，并在 `live_video_pair_check` 中记录结果。相机视频时间邻近只表示接收关系。
- 标定 `T = float32(AD) × float32(a) + float32(b)` 来自同一温度帧的线性标定快照，并和实际相机配置指纹核对。图像条目关联相机配置、标定和温度源帧键（连接、帧号、RTP 时间戳）。每个触发使用触发后独立源帧，保存图片前拒绝重复帧和已失效的标定。
- `delta_s` 为照片温度源帧接收单调时间减去问卷首次有效提交单调时间。壁钟字段包含时区，用于展示和跨场次追溯。数据不推算提问起点或硬件曝光时刻；采集端不按时间差剔除已拍照片。
- 环境可引用同一批次的有效原始实测，保留源到访、测量编号、原读表和录入时刻。新到访另记本次录入时刻。环境时差随案保存，供后续核对。
- 完成时核对每张成功保存照片的 TIFF、PNG 哈希和 AD 数据键；总表按 `image_id` 更新。原始记录和收尾状态先写入 JSON，便于在同目录重开时恢复中断场次。应用使用目录锁限制同一个输出根的同时写入。

## samples.csv 字段

| 字段 | 含义／单位 |
| --- | --- |
| `image_id, subject_id, visit_id, vote_id` | 图像、匿名受试者、到访、问卷 ID；照片 ID 同文件基本名 |
| `tiff_path, png_path` | 从 WinterP1 根目录出发的相对路径 |
| `source_time_iso, pose, burst_id, burst_seq` | 带时区源帧接收时刻、`front/left/right`、到访内拍摄组、组内编号（从 1 开始） |
| `location, distance_m` | 实际地点和布置距离（m） |
| `tsv, tcv, tpv, scale_version` | 最新版本的三个原始量表编码、量表版本 |
| `vote_time_iso, delta_s` | 首次有效提交时刻、照片相对该时刻的秒数 |
| `air_temp_c, rh_pct, globe_temp_c, wind_speed_ms` | 实测气温（℃）、相对湿度（%）、黑球温度（℃）、风速（m/s） |
| `clo` | 已核对衣物组合的估算衣阻（clo）；缺依据留空 |
| `age, sex, height_cm, weight_kg, bmi` | 年龄（岁）、性别代码、身高（cm）、体重（kg）、BMI（kg/m²） |
| `building_stay, sharing_scope` | 建筑停留时长和共享范围原始编码，显示含义在 `visit.json` |

## 衣阻规则

规则版本 `p1-clo-ashrae55-2010h-v1`。沿用旧衣物目录，由 ASHRAE 55-2010 Addendum h 附录 B 方法 3 分项相加。普通长裤、普通内衣和卫衣等宽泛分类使用 JSON 中明示的近似衣物映射。未知分组或缺少可靠映射的衣物（如羽绒服）保留空的组合 clo，可查看已有分项小计。选择明确未穿的组才按零计入。「无保暖衣」只确定无保暖内层。该值用于站立时的现场估算。 [ASHRAE 附录 B 和服装分项表](https://www.ashrae.org/file%20library/technical%20resources/standards%20and%20guidelines/standards%20addenda/55_2010_h_final.pdf#page=5)

## 模拟验收入口

以下 Windows PowerShell 命令使用 Qt 输入事件操作正常模拟 GUI。输出文件由采集程序生成，指定一个空目录。Linux 使用 `.venv/bin/python`，以 `/` 分隔路径，并将对应环境变量写在命令前。

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONUTF8 = '1'
.\.venv\Scripts\python.exe -m tools.p1_shutter_demo --output .tmp\p1_v2_demo\WinterP1 --screenshots .tmp\p1_v2_demo\screens
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_acq_p1_shutter.py -v
```

AT600P 实机需复核相机配置读回、关闭 OSD、预览和温度流的接收时差、三张连拍的器材时延、断流及重新连接。绝对温度准确度需要相应的独立验证。
