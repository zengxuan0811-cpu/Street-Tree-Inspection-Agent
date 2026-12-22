# 丰台行道树巡检计划

丰台区行道树巡检原型，支持历史预警推演、班组出发地地图选点和优先路段结果展示。

## 部署

把本目录内全部文件放在 `zengxuan0811-cpu/Street-Tree-Inspection-Agent` 仓库根目录，保留 `.streamlit/config.toml`。
登录 https://share.streamlit.io/ 后用 `Create app`，选择分支 `main`、入口 `app.py`、Python 3.12。
部署完成后分享生成的应用网址。此仓库和应用按公开方式发布。

## 本地运行

```sh
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

地点和道路数据 © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)，采用 ODbL 许可，提取文件来自 [Geofabrik](https://download.geofabrik.de/asia/china/beijing/)。Leaflet 许可证见 [static/leaflet/LICENSE](static/leaflet/LICENSE)。
