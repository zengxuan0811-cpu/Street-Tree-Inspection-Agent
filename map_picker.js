let roadData;
const mountedMaps = new WeakMap();
const viewportStates = new Map();
const streetAttribution = '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap</a>';
const vectorStyle = "https://tiles.openfreemap.org/styles/liberty";
const cdn = "https://cdn.jsdelivr.net/npm/";
let vectorAssets;

function asset(tag, url, integrity) {
  return new Promise((resolve, reject) => {
    const element = document.createElement(tag);
    element.integrity = integrity;
    element.crossOrigin = "anonymous";
    element.onload = resolve;
    element.onerror = () => { element.remove(); reject(new Error("Vector map assets unavailable")); };
    if (tag === "link") {
      element.rel = "stylesheet";
      element.href = url;
    } else element.src = url;
    document.head.append(element);
  });
}

function loadVectorMaps() {
  if (!vectorAssets) {
    vectorAssets = Promise.all([
      asset("link", cdn + "maplibre-gl@4.7.1/dist/maplibre-gl.css",
        "sha384-MinO0mNliZ3vwppuPOUnGa+iq619pfMhLVUXfC4LHwSCvF9H+6P/KO4Q7qBOYV5V"),
      asset("script", cdn + "maplibre-gl@4.7.1/dist/maplibre-gl.js",
        "sha384-SYKAG6cglRMN0RVvhNeBY0r3FYKNOJtznwA0v7B5Vp9tr31xAHsZC0DqkQ/pZDmj"),
    ]).then(() => asset("script", cdn + "@maplibre/maplibre-gl-leaflet@0.1.4/leaflet-maplibre-gl.js",
      "sha384-tXYNKOHx4T02jMP7YYCtBxPIv1B5gaA5mcVPBzqMp6d7VzWzxJgI2aWF/nJLrQdS"));
  }
  return vectorAssets;
}

function mapPopup(title, detail) {
  const content = document.createElement("div");
  content.className = "patrol-map-popup";
  const heading = document.createElement("strong");
  heading.textContent = title;
  content.append(heading, textLabel(detail));
  return content;
}

function locateControl(map, leaflet, label, bounds) {
  const control = new leaflet.Control({ position: "topleft" });
  control.onAdd = () => {
    const wrapper = leaflet.DomUtil.create("div", "leaflet-bar");
    const button = leaflet.DomUtil.create("button", "map-fit-button", wrapper);
    button.type = "button";
    button.textContent = label;
    leaflet.DomEvent.disableClickPropagation(wrapper);
    leaflet.DomEvent.on(button, "click", () => {
      const area = bounds();
      if (area.isValid()) map.fitBounds(area, { padding: [35, 35], maxZoom: 16 });
    });
    return wrapper;
  };
  control.addTo(map);
}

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
    const remembered = viewportStates.get(data.preserveView) || {};
    const center = remembered.center || (selected ? [selected.lat, selected.lng] : [39.855, 116.277]);
    const zoom = remembered.zoom ?? selected?.zoom ?? (selected ? 15 : 12);
    const watch = Array.isArray(data.patrolStations);
    frame.classList.toggle("patrol-watch-frame", watch);
    map = leaflet.map(root, { preferCanvas: true, zoomSnap: 1, maxZoom: 20, scrollWheelZoom: false, zoomControl: false })
      .setView(center, zoom);
    leaflet.control.zoom({ zoomInTitle: "放大地图", zoomOutTitle: "缩小地图" }).addTo(map);
    map.attributionControl.setPrefix(false);
    map.attributionControl.addAttribution(streetAttribution);
    root.classList.toggle("fengtai-map-pick", !data.readonly);
    const raster = leaflet.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxNativeZoom: 19, maxZoom: 20, className: "ops-basemap",
    });
    const local = leaflet.layerGroup();
    const layers = leaflet.control.layers(
      { "街道底图": raster, "丰台离线路网": local }, {}, { position: "topright" }
    ).addTo(map);
    const layerToggle = layers.getContainer().querySelector(".leaflet-control-layers-toggle");
    layerToggle.title = "切换底图和图层";
    layerToggle.setAttribute("aria-label", "切换底图和图层");
    leaflet.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);
    if (remembered.base === "丰台离线路网") local.addTo(map);
    else raster.addTo(map);
    let preferred = remembered.base;
    map.on("baselayerchange", ({ name }) => {
      preferred = name;
      if (data.preserveView) {
        const view = viewportStates.get(data.preserveView) || {};
        viewportStates.set(data.preserveView, { ...view, base: name });
      }
    });
    if (data.preserveView) map.on("moveend", () => {
      const view = viewportStates.get(data.preserveView) || {};
      viewportStates.set(data.preserveView, { ...view, center: map.getCenter(), zoom: map.getZoom() });
    });
    localRoads().then((roads) => {
      if (disposed) return;
      leaflet.geoJSON(roads, {
        interactive: false,
        style: { color: "#547d7c", weight: 1.25, opacity: .57 },
      }).addTo(local);
    }).catch(() => {
      if (!disposed && map.hasLayer(local)) map.removeLayer(local).addLayer(raster);
    });
    raster.on("tileerror", () => {
      if (!map.hasLayer(raster) || map.hasLayer(local)) return;
      map.removeLayer(raster).addLayer(local);
    });
    loadVectorMaps().then(() => {
      if (disposed || !window.maplibregl?.Map || !window.WebGL2RenderingContext) return;
      const hd = window.MaplibreGLLeaflet.maplibreGL({
        style: vectorStyle, maxZoom: 20,
        attribution: '<a href="https://openfreemap.org/">OpenFreeMap</a> · © OpenMapTiles',
      });
      const hdName = "高清矢量街道";
      layers.addBaseLayer(hd, hdName);
      function fallback() {
        if (disposed || !map.hasLayer(hd)) return;
        map.removeLayer(hd).addLayer(raster);
      }
      hd.on("add", () => {
        const gl = hd.getMaplibreMap();
        gl.once("error", () => { if (!gl.isStyleLoaded()) fallback(); });
      });
      if (!preferred || preferred === hdName) {
        map.addLayer(hd);
        const gl = hd.getMaplibreMap();
        gl.once("load", () => {
          if (!disposed && map.hasLayer(hd)) map.removeLayer(raster).removeLayer(local);
        });
      }
    }).catch(() => {
      if (!disposed && !map.hasLayer(raster) && !map.hasLayer(local)) raster.addTo(map);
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
      const tones = { active: "#ae4b2e", quiet: "#397b70", missing: "#9a6f2a" };
      if (data.impact?.coordinates?.length) {
        const impactStyle = () => ({ color: "#a64c34",
          weight: map.getZoom() >= 14 ? 2.7 : 1.25, opacity: map.getZoom() >= 14 ? .74 : .58 });
        const impact = leaflet.geoJSON(data.impact, {
          interactive: false, style: impactStyle,
        }).addTo(map);
        map.on("zoomend", () => impact.setStyle(impactStyle()));
        layers.addOverlay(impact, "达标路段");
      }
      if (data.imported) {
        const added = leaflet.geoJSON(data.imported, {
          style: { color: "#4e7a9d", fillOpacity: .13, weight: 2.6, opacity: .9 },
          pointToLayer: (_, point) => leaflet.circleMarker(point, {
            radius: 6, weight: 2, color: "#fff", fillColor: "#4e7a9d", fillOpacity: .95,
          }),
          onEachFeature: (record, layer) => layer.bindTooltip(textLabel(record.properties.name)),
        }).addTo(map);
        layers.addOverlay(added, "导入的地图图层");

        locateControl(map, leaflet, "导入", () => added.getBounds());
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
      if (data.crewRoutes?.length) {
        const svg = leaflet.svg({ padding: .6 });
        const paths = leaflet.featureGroup().addTo(feature);
        for (const crew of data.crewRoutes) {
          const coordinates = crew.points.map(({lat, lng}) => [lat, lng]);
          const shapes = crew.lines ?? [coordinates];
          for (const line of shapes) {
            leaflet.polyline(line, { color: "white", weight: 6, opacity: .85, interactive: false }).addTo(paths);
            const stroke = leaflet.polyline(line, { color: crew.color, weight: 3.6, opacity: .95, renderer: svg,
              className: "patrol-flow-line", dashArray: "10 8" }).addTo(paths);
            if (crew.label) stroke.bindTooltip(textLabel(crew.label));
          }
          for (const link of crew.links ?? []) {
            leaflet.polyline(link, { color: crew.color, weight: 2, opacity: .68, dashArray: "2 7",
              interactive: false, renderer: svg, className: "patrol-flow-line" }).addTo(paths);
          }
        }
        if (watch) layers.addOverlay(paths, "班组路线");
      }
      if (data.patrolStations?.length) {
        const positions = leaflet.featureGroup().addTo(feature);
        const tones = { done: "#176b52", hazard: "#a13332", review: "#946014", pending: "#4b606d" };
        for (const point of data.patrolStations) {
          if (point.geometry && point.tone !== "pending") {
            leaflet.geoJSON(point.geometry, {
              interactive: false, style: { color: tones[point.tone], weight: 5, opacity: .94 },
            }).addTo(positions);
          }
          const icon = leaflet.divIcon({ className: `fengtai-route-pin patrol-station station-${point.tone}`,
            html: textLabel(point.badge), iconSize: [34, 29], iconAnchor: [17, 14] });
          leaflet.marker([point.lat, point.lng], { icon, title: point.label })
            .bindTooltip(textLabel(point.label)).bindPopup(mapPopup(point.label, point.details)).addTo(positions);
        }
        layers.addOverlay(positions, "巡检与回执点位");
        locateControl(map, leaflet, "定位任务", () => positions.getBounds());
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
      if (!remembered.center) pendingBounds = feature.getBounds();
      if (watch) message.textContent = data.patrolStations.length
        ? (data.patrolPreview ? "动态线表示建议巡检路线。点选编号可查站序与预计到达时间。"
          : "动态线表示班组计划路线。点选编号可查到达时间和最新回执状态。")
        : "点选气象格点查看峰值阵风与预计影响范围。";
      else if (data.timeline) message.textContent = "砖红光环表示预计有达标阵风。编号为班组和站序，点选可查时点进度。";
      else if (data.networkLines) message.textContent = "深绿实线沿道路，砖红色标出巡检路段，短虚线连接路网与任务点。";
      else if (data.inspect) message.textContent = data.imported
        ? "点击气象点查看预报，或用左侧「导入」定位叠加图层。"
        : "点击气象格点查看位置、峰值阵风和关联路段。";
      else message.textContent = data.forecast?.length ? "砖红为预计达标，青绿为未见达标，黄褐色为预报不完整。"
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
    if (data.preserveView) {
      const overlays = [...layers.getContainer().querySelectorAll(".leaflet-control-layers-overlays input")];
      for (const item of overlays) {
        if (item.checked && remembered.hidden?.includes(item.parentElement.textContent.trim())) item.click();
      }
      map.on("overlayadd overlayremove", ({ name, type }) => {
        const view = viewportStates.get(data.preserveView) || {};
        const hidden = new Set(view.hidden);
        if (type === "overlayremove") hidden.add(name);
        else hidden.delete(name);
        viewportStates.set(data.preserveView, { ...view, hidden: [...hidden] });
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
