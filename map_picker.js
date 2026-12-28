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
    map = leaflet.map(root, { preferCanvas: true, zoomSnap: 0.5, scrollWheelZoom: false })
      .setView(center, selected?.zoom ?? (selected ? 15 : 12));
    map.attributionControl.setPrefix(false);
    map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>');
    root.classList.toggle("fengtai-map-pick", !data.readonly);
    const tiles = leaflet.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, className: "ops-basemap" });
    tiles.addTo(map);
    localRoads().then((roads) => {
      if (disposed) return;
      leaflet.geoJSON(roads, {
        interactive: false,
        style: { color: "#547d7c", weight: 1.3, opacity: 0.55 },
      }).addTo(map).bringToBack();
    }).catch(() => {});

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
      const tones = { active: "#ae4b2e", quiet: "#397b70", missing: "#9a6f2a" };
      for (const forecast of data.forecast ?? []) {
        if (forecast.tone === "active") {
          leaflet.circleMarker([forecast.lat, forecast.lng], {
            radius: 17, color: "#d67655", weight: 2, opacity: .48, fillOpacity: .08, interactive: false,
          }).addTo(feature);
        }
        leaflet.circleMarker([forecast.lat, forecast.lng], {
          radius: 8, color: "white", weight: 2, fillOpacity: .92, fillColor: tones[forecast.tone],
        }).bindTooltip(textLabel(forecast.label)).addTo(feature);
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
      else message.textContent = data.forecast?.length ? "砖红为预计达标，绿色为未见达标，黄褐色为预报不完整。"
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
