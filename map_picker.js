let roadData;
const mountedMaps = new WeakMap();

function textLabel(value) {
  const label = document.createElement("span");
  label.textContent = value;
  return label;
}

function localRoads() {
  if (!roadData) {
    const page = new URL(window.location.href);
    const cloud = page.pathname.startsWith("/~/+/");
    const paths = cloud
      ? ["/~/+/app/static/local_roads.geojson", "/app/static/local_roads.geojson"]
      : [new URL("app/static/local_roads.geojson", document.baseURI).href, "/app/static/local_roads.geojson"];
    roadData = (async () => {
      for (const path of new Set(paths)) {
        try {
          const response = await fetch(path);
          if (!response.ok) continue;
          const value = await response.json();
          if (["FeatureCollection", "MultiLineString", "LineString"].includes(value?.type)) return value;
        } catch (error) {
          // The configured tile layer remains available if a static proxy strips this path.
        }
      }
      throw new Error("Local road layer unavailable");
    })().catch((error) => {
      roadData = undefined;
      throw error;
    });
  }
  return roadData;
}

export default function ({ parentElement, data, setStateValue }) {
  const frame = parentElement.querySelector(".fengtai-map-frame");
  const message = parentElement.querySelector(".fengtai-map-status");
  mountedMaps.get(frame)?.();
  const root = document.createElement("div");
  root.className = "fengtai-departure-map";
  frame.replaceChildren(root);
  const selected = data.selected;
  const leaflet = window.L;
  let map;
  let observer;
  let disposed = false;
  let pendingBounds;

  function dispose() {
    if (disposed) return;
    disposed = true;
    observer?.disconnect();
    try {
      map?.remove();
    } catch (error) {
      console.warn("Could not remove an old map layer", error);
    } finally {
      root.remove();
      if (mountedMaps.get(frame) === dispose) mountedMaps.delete(frame);
    }
  }
  mountedMaps.set(frame, dispose);

  try {
    const center = selected ? [selected.lat, selected.lng] : [39.855, 116.277];
    map = leaflet.map(root, { preferCanvas: true, zoomSnap: 0.5, scrollWheelZoom: false, zoomControl: false })
      .setView(center, selected?.zoom ?? (selected ? 15 : 12));
    leaflet.control.zoom({ zoomInTitle: "放大地图", zoomOutTitle: "缩小地图" }).addTo(map);
    map.attributionControl.setPrefix(false);
    map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>');
    root.classList.toggle("fengtai-map-pick", !data.readonly);
    const raster = leaflet.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19, className: "ops-basemap",
    });
    const vector = leaflet.layerGroup();
    const local = leaflet.layerGroup();
    const layers = leaflet.control.layers(
      { "丰台路网": vector, "OpenStreetMap 街道": raster }, {}, { position: "topright" }
    ).addTo(map);
    const layerToggle = layers.getContainer().querySelector(".leaflet-control-layers-toggle");
    layerToggle.title = "切换底图和图层";
    layerToggle.setAttribute("aria-label", "切换底图和图层");
    leaflet.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);
    if (data.inspect) vector.addTo(map);
    else raster.addTo(map);
    vector.addLayer(local);
    localRoads().then((roads) => {
      if (disposed) return;
      leaflet.geoJSON(roads, {
        interactive: false,
        style: { color: "#6d786d", weight: 1.25, opacity: .57 },
      }).addTo(local);
    }).catch(() => {
      if (!disposed && map.hasLayer(vector)) raster.addTo(map);
    });
    raster.on("tileerror", () => {
      if (!map.hasLayer(raster) || map.hasLayer(vector)) return;
      map.removeLayer(raster).addLayer(vector);
    });

    let marker;
    let scopeCircle;
    function mark(lat, lng) {
      if (marker) marker.setLatLng([lat, lng]);
      else marker = leaflet.circleMarker([lat, lng], {
        radius: 8, color: "#fff", weight: 2, fillColor: "#a64c34", fillOpacity: 1, interactive: false,
      }).addTo(map);
      if (data.radius) {
        if (scopeCircle) scopeCircle.setLatLng([lat, lng]);
        else scopeCircle = leaflet.circle([lat, lng], {
          radius: 1000 * data.radius, color: "#425c4d", weight: 2, fillOpacity: 0.13, interactive: false,
        }).addTo(map).bringToBack();
      }
      message.textContent = `已选位置 ${lng.toFixed(5)}°E，${lat.toFixed(5)}°N`;
    }

    if (data.readonly) {
      const feature = leaflet.featureGroup().addTo(map);
      const tones = { active: "#b13a15", quiet: "#69706b", missing: "#a46f1d" };
      if (data.impact?.coordinates?.length) {
        const impact = leaflet.geoJSON(data.impact, {
          interactive: false, style: { color: "#b73714", weight: 3.3, opacity: .86 },
        }).addTo(map);
        layers.addOverlay(impact, "达标路段");
      }
      if (data.imported) {
        const added = leaflet.geoJSON(data.imported, {
          style: { color: "#294f83", fillOpacity: .13, weight: 2.6, opacity: .9 },
          pointToLayer: (_, point) => leaflet.circleMarker(point, {
            radius: 6, weight: 2, color: "#fff", fillColor: "#294f83", fillOpacity: .95,
          }),
          onEachFeature: (record, layer) => layer.bindTooltip(textLabel(record.properties.name)),
        }).addTo(map);
        layers.addOverlay(added, "导入的地图图层");

        const locate = new leaflet.Control({ position: "topleft" });
        locate.onAdd = () => {
          const wrapper = leaflet.DomUtil.create("div", "leaflet-bar");
          const button = leaflet.DomUtil.create("button", "map-fit-button", wrapper);
          button.type = "button";
          button.textContent = "导入";
          button.title = "定位导入图层";
          button.setAttribute("aria-label", "定位导入图层");
          leaflet.DomEvent.disableClickPropagation(wrapper);
          leaflet.DomEvent.on(button, "click", () => {
            const bounds = added.getBounds();
            if (bounds.isValid()) map.fitBounds(bounds, { padding: [25, 25], maxZoom: 16 });
          });
          return wrapper;
        };
        locate.addTo(map);
      }
      const points = leaflet.featureGroup().addTo(feature);
      if (data.inspect && data.forecast?.length) layers.addOverlay(points, "气象格点");
      for (const forecast of data.forecast ?? []) {
        if (forecast.tone === "active") {
          leaflet.circleMarker([forecast.lat, forecast.lng], {
            radius: 17, color: "#d67655", weight: 2, opacity: .48, fillOpacity: .08, interactive: false,
          }).addTo(points);
        }
        leaflet.circleMarker([forecast.lat, forecast.lng], {
          radius: 8, color: "white", weight: 2, fillOpacity: .92, fillColor: tones[forecast.tone],
        }).bindTooltip(textLabel(forecast.label)).addTo(points);
      }
      for (const road of data.segments ?? []) {
        leaflet.geoJSON(road, { style: { color: "#a64c34", weight: 4, opacity: 0.9 } }).addTo(feature);
      }
      for (const line of data.networkLines ?? []) {
        leaflet.polyline(line, { color: "#315d49", weight: 5, opacity: .9 }).addTo(feature);
      }
      for (const line of data.connectors ?? []) {
        leaflet.polyline(line, { color: "#7e795e", weight: 2, dashArray: "3 6" }).addTo(feature);
      }
      for (const crew of data.crewRoutes ?? []) {
        const coordinates = crew.points.map(({lat, lng}) => [lat, lng]);
        leaflet.polyline(coordinates, { color: crew.color, weight: 2.6, dashArray: "7 7" }).addTo(feature);
      }
      for (const point of data.timeline ?? []) {
        const icon = leaflet.divIcon({ className: `fengtai-route-pin timeline-${point.tone}`,
          html: textLabel(point.badge), iconSize: [29, 26], iconAnchor: [14, 13] });
        leaflet.marker([point.lat, point.lng], { icon, title: point.label }).bindTooltip(textLabel(point.label)).addTo(feature);
      }
      if (data.route?.length > 1 && !data.networkLines) {
        leaflet.polyline(data.route.map(({ lat, lng }) => [lat, lng]), {
          color: data.color || "#264f44", dashArray: "7 7", weight: 3, opacity: 0.86,
        }).addTo(feature);
      }
      for (const [index, stop] of (data.route ?? []).entries()) {
        const label = stop.label || `第 ${index} 站`;
        if (data.numbered) {
          if (index && stop.lat === data.route[0].lat && stop.lng === data.route[0].lng && label.startsWith("返回")) continue;
          const icon = leaflet.divIcon({ className: "fengtai-route-pin", html: textLabel(index || "起"),
            iconSize: [24, 24], iconAnchor: [12, 12] });
          leaflet.marker([stop.lat, stop.lng], { icon, title: label }).bindTooltip(textLabel(label)).addTo(feature);
          continue;
        }
        leaflet.circleMarker([stop.lat, stop.lng], { radius: 7, color: "white", weight: 2, fillOpacity: 1,
          fillColor: index === 0 ? "#2c6153" : "#ac583d" }).bindTooltip(textLabel(label)).addTo(feature);
      }
      pendingBounds = feature.getBounds();
      if (data.timeline) message.textContent = "带光环的砖红点为本小时预计达标格点。站点编号表示班组和站序，绿色为预计已查，金色为预计巡检中。";
      else if (data.networkLines) message.textContent = "深绿实线沿道路，砖红色标出巡检路段，短虚线连接路网与任务点。";
      else if (data.inspect) message.textContent = data.imported
        ? "点击气象点查看预报，或用左侧「导入」定位叠加图层。"
        : "点击气象格点查看位置、峰值阵风和关联路段。";
      else message.textContent = data.forecast?.length ? "朱红为预计达标，灰绿为未见达标，琥珀色为预报不完整。"
        : "实线为目标路段，虚线为班组访问顺序。";
    } else {
      if (selected) mark(selected.lat, selected.lng);
      else message.textContent = data.hint || "在地图上点选位置，选中的坐标会显示在下方。";
      map.on("click", ({ latlng }) => {
        const lat = +latlng.lat.toFixed(6);
        const lng = +latlng.lng.toFixed(6);
        mark(lat, lng);
        setStateValue("picked", { lat, lng, zoom: map.getZoom() });
      });
    }
    observer = new ResizeObserver(() => {
      if (disposed || !root.clientWidth || !root.clientHeight) return;
      map.invalidateSize({ pan: false });
      if (pendingBounds?.isValid()) {
        map.fitBounds(pendingBounds, { padding: [22, 22], maxZoom: 15 });
        pendingBounds = undefined;
      }
    });
    observer.observe(root);
  } catch (error) {
    console.error(error);
    dispose();
    message.textContent = data.readonly ? "地图暂时无法加载，可查看下方的站序或数据表。"
      : "地图暂时无法加载。地点搜索和经纬度输入仍可使用。";
  }
  return dispose;
}
