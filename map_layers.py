"""Read small WGS84 GIS overlays without using them as forecast boundaries."""

import json
import math
from xml.etree import ElementTree


MAX_BYTES = 6 * 1024 * 1024
MAX_POINTS = 120_000
DEPTH = {"Point": 0, "MultiPoint": 1, "LineString": 1, "MultiLineString": 2, "Polygon": 2, "MultiPolygon": 3}


def layer_geometry(data, filename):
    if len(data) > MAX_BYTES:
        raise ValueError("地图图层大小须在 6 MB 内。")
    text = data.decode("utf-8-sig")
    if filename.lower().endswith(".kml"):
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            raise ValueError("地图文件不能包含外部文档声明。")
        source = ElementTree.fromstring(text)
        features = []
        for key, kind in (("Point", "Point"), ("LineString", "LineString"), ("Polygon", "Polygon")):
            for node in source.findall(f".//{{*}}{key}"):
                rows = [[list(map(float, value.split(",")[:2])) for value in item.text.split()]
                        for item in node.findall(".//{*}coordinates") if item.text]
                if rows and rows[0]:
                    coords = rows[0][0] if key == "Point" else rows[0] if key == "LineString" else rows
                    features.append({"type": "Feature", "geometry": {"type": kind, "coordinates": coords}})
    else:
        source = json.loads(text)
        if not isinstance(source, dict):
            raise ValueError("请选择有效的 GeoJSON 对象。")
        if source.get("crs"):
            crs = json.dumps(source["crs"]).lower()
            if "4326" not in crs and "crs84" not in crs:
                raise ValueError("请将图层坐标转换为 WGS84（EPSG:4326）。")
        features = source.get("features", []) if source.get("type") == "FeatureCollection" else [source]
    if not isinstance(features, list) or not features:
        raise ValueError("没有可显示的点、线或面。")
    point_count = 0

    def validate(values, depth):
        nonlocal point_count
        if not isinstance(values, list) or not values:
            raise ValueError("图层包含空几何。")
        if depth:
            return [validate(item, depth - 1) for item in values]
        if len(values) < 2 or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in values[:2]):
            raise ValueError("点位需要有效经纬度。")
        lng, lat = values[:2]
        if abs(lng) > 180 or abs(lat) > 90:
            raise ValueError("图层坐标不在 WGS84 经纬度范围内。")
        point_count += 1
        if point_count > MAX_POINTS:
            raise ValueError("图层点位过多，请先简化几何。")
        return [lng, lat]

    output = []
    for item in features:
        if not isinstance(item, dict):
            raise ValueError("图层要素需要有效的几何对象。")
        geometry = item.get("geometry") if item.get("type") == "Feature" else item
        if not isinstance(geometry, dict) or geometry.get("type") not in DEPTH:
            raise ValueError("只支持点、线、面及其多要素集合。")
        kind = geometry["type"]
        props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
        label = str(props.get("name") or props.get("名称") or "导入要素")[:90]
        output.append({"type": "Feature", "properties": {"name": label},
                       "geometry": {"type": kind, "coordinates": validate(geometry.get("coordinates"), DEPTH[kind])}})
    return {"type": "FeatureCollection", "features": output}
