# 风来之前 · 丰台行道树巡检调度台

[打开公开应用](https://zengxuan0811-cpu-street-tree-inspection-agent-app-tshpmh.streamlit.app/)

- **风前部署**。拉取未来 24 或 48 小时的小时阵风预报，或按正式公告录入大风时段。按丰台全区或地图圈定范围重算路段优先级，估算各班组在大风到达前可完成的任务。
- **历史推演**。使用预警发布时已经公开的备案及道路版本。首页可一键复现 2024 年 5 月 30 日 14:10 的蓝色预警案例，两组各 180 分钟并分别从丰台站和北京南站出发。
- **班组任务单**。总览优先显示最高优先级的计划覆盖率。每组可在地图上切换原方案、仅调整访问顺序、调整后补一段。采用后同步更新任务单、预计抵达时间和候补清单。
- **逐站明细**。分行展示气象预报、历史工单、街景树点和周边设施的证据及对应事项。可打印 HTML，或把班组交接 JSON 发给在另一设备上登记的巡检员。
- **现场回执**。登记正常、发现隐患或需要复查，附照片后下载 ZIP。回执保留在当前会话，设备或会话之间使用下载的文件交接。部署回执 ZIP 可导入调度台，更新下轮排序使用的现场线索。

## 数据与估算口径

当前覆盖北京市丰台区。2023–2024 年已公开的应急处置备案用于学习不同道路类别的历史倒折报告密度，并给关联路段提供历史线索。同一备案的多个候选路段分摊其对密度的影响。街景树点是待核对线索，现有数据缺少完整的单株健康档案和逐株巡检样本。优先分表示复查先后，不能当作单株倒伏概率。在线阵风采用 [Open-Meteo](https://open-meteo.com/en/docs) 的预报并按设定值触发筛查。正式预警由调度员录入。

班组工时包括路上、现场检查和所选的返程。路线对照保留首站、已有任务和其它班组的安排，只在相同优先级内改变访问顺序，并检查能否补入一段最高优先级路段。计划覆盖率以本轮排序后该级别的全部路段为分母。到达时间用估算路程和班组速度计算，地图虚线连接访问顺序。现场通行与作业条件需人工核对。

地点与道路数据 © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，采用 ODbL 许可，提取文件来自 [Geofabrik](https://download.geofabrik.de/asia/china/beijing/)。Leaflet 许可证见 [static/leaflet/LICENSE](static/leaflet/LICENSE)。封面为巡检场景插画。

## 运行

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Streamlit Community Cloud 使用 `main` 分支下的 `app.py` 作为入口，保留 `.streamlit/config.toml`。
