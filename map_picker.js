let roadData;

export default function ({ parentElement, data, setTriggerValue }) {
  const mapElement = parentElement.querySelector(".fengtai-departure-map");
  const message = parentElement.querySelector(".fengtai-map-status");
  let map;
  let observer;
  let disposed = false;
  let pendingBounds;

  try {
    const leaflet = globalThis.L;
    const selected = data.selected;
    const center = selected ? [selected.lat, selected.lng] : [39.855, 116.277];
    map = leaflet.map(mapElement).setView(center, selected?.zoom ?? (selected ? 15 : 12));
    map.attributionControl.setPrefix(false);
    const attribution = '<a href="https://www.openstreetmap.org/copyright">© OpenStreetMap contributors</a>';
    map.attributionControl.addAttribution(attribution);

    const tiles = leaflet.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19 });
    tiles.addTo(map);

    if (data.showRoads) {
      roadData ??= fetch("app/static/local_roads.geojson").then((response) => response.json());
      roadData.then((roads) => {
        if (disposed) return;
        leaflet.geoJSON(roads, {
          interactive: false,
          style: { color: "#647d93", weight: 1.6, opacity: 0.65 },
        }).addTo(map);
      }).catch(() => { roadData = undefined; });
    }

    let marker;
    function showPoint(lat, lng) {
      if (marker) marker.setLatLng([lat, lng]);
      else marker = leaflet.circleMarker([lat, lng], {
        radius: 8, color: "#fff", weight: 2, fillColor: "#d4662f", fillOpacity: 1, interactive: false,
      }).addTo(map);
      message.textContent = `已选位置  ${lng.toFixed(6)}°E，${lat.toFixed(6)}°N`;
    }

    if (data.readonly && data.segment) {
      const route = leaflet.geoJSON(data.segment, { style: { color: "#bb531f", weight: 6 } }).addTo(map);
      pendingBounds = route.getBounds();
      message.textContent = "橙色线表示路段在主表中的范围。";
    } else {
      if (selected) showPoint(selected.lat, selected.lng);
      else message.textContent = "点击地图为当前班组设置出发地。";
      map.on("click", ({ latlng }) => {
        const { lat, lng } = latlng;
        showPoint(lat, lng);
        setTriggerValue("picked", { lat, lng, zoom: map.getZoom() });
      });
    }
    observer = new ResizeObserver(() => {
      if (!mapElement.clientWidth || !mapElement.clientHeight) return;
      map.invalidateSize({ pan: false });
      if (pendingBounds?.isValid()) {
        map.fitBounds(pendingBounds, { padding: [30, 30], maxZoom: 17 });
        pendingBounds = undefined;
      }
    });
    observer.observe(mapElement);
  } catch (error) {
    console.error(error);
    message.textContent = "地图暂时无法加载。可以通过地点搜索设置出发地。";
  }

  return () => {
    disposed = true;
    observer?.disconnect();
    map?.remove();
  };
}
