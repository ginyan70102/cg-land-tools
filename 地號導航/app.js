(() => {
  'use strict';

  const STORAGE_KEYS = {
    googleApiKey: 'parcel_nav_google_api_key',
    customParcels: 'parcel_nav_custom_parcels',
    parcelsSourceName: 'parcel_nav_parcels_source_name',
    basemap: 'parcel_nav_basemap',
    travelMode: 'parcel_nav_travel_mode'
  };

  // NLSC public WMTS tile endpoints (EPSG:3857)
  const NLSC_TILES = {
    photo2: 'https://wmts.nlsc.gov.tw/wmts/PHOTO2/default/GoogleMapsCompatible/{z}/{y}/{x}',
    photo_mix: 'https://wmts.nlsc.gov.tw/wmts/PHOTO_MIX/default/GoogleMapsCompatible/{z}/{y}/{x}',
    emap: 'https://wmts.nlsc.gov.tw/wmts/EMAP/default/GoogleMapsCompatible/{z}/{y}/{x}',
    landsect: 'https://wmts.nlsc.gov.tw/wmts/LANDSECT/default/GoogleMapsCompatible/{z}/{y}/{x}'
  };

  // Demo GeoJSON parcels (clearly labeled as non-official sample data for testing UX)
  const DEMO_PARCELS = {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: {
          sect: '示範段（非真實地籍）',
          landno: '0123-0000',
          note: '點擊下方按鈕可開啟 Google Maps 道路導航'
        },
        geometry: {
          type: 'Polygon',
          coordinates: [[
            [120.64015, 24.16185],
            [120.64125, 24.16185],
            [120.64125, 24.16265],
            [120.64015, 24.16265],
            [120.64015, 24.16185]
          ]]
        }
      },
      {
        type: 'Feature',
        properties: {
          sect: '示範段（非真實地籍）',
          landno: '0124-0001',
          note: '示範地號，可自行匯入 KML / GeoJSON 替換'
        },
        geometry: {
          type: 'Polygon',
          coordinates: [[
            [120.64135, 24.16185],
            [120.64235, 24.16185],
            [120.64235, 24.16250],
            [120.64135, 24.16250],
            [120.64135, 24.16185]
          ]]
        }
      },
      {
        type: 'Feature',
        properties: {
          sect: '示範段（非真實地籍）',
          landno: '0125-0000',
          note: '示範地號，支援搜尋與道路導航'
        },
        geometry: {
          type: 'Polygon',
          coordinates: [[
            [120.64055, 24.16095],
            [120.64185, 24.16095],
            [120.64185, 24.16170],
            [120.64055, 24.16170],
            [120.64055, 24.16095]
          ]]
        }
      }
    ]
  };

  const state = {
    engine: 'leaflet', // 'leaflet' | 'google'
    basemap: localStorage.getItem(STORAGE_KEYS.basemap) || 'photo2',
    googleApiKey: localStorage.getItem(STORAGE_KEYS.googleApiKey) || '',
    travelMode: localStorage.getItem(STORAGE_KEYS.travelMode) || 'driving',
    showLandsect: true,
    landsectOpacity: 0.85,
    showParcels: true,
    parcelOpacity: 0.85,
    parcelData: null,
    parcelSourceName: '示範地號（非官方真實地籍）',
    parcelIndex: [],
    currentPos: null, // { lat, lng, accuracy }
    watchId: null,
    autoCenter: false,
    target: null, // { lat, lng, title, subtitle }
    toastTimer: null
  };

  // Leaflet references
  let leafletMap = null;
  let leafletBaseLayers = {};
  let leafletLandsectLayer = null;
  let leafletParcelLayer = null;
  let leafletUserMarker = null;
  let leafletUserAccuracy = null;
  let leafletTargetMarker = null;

  // Google Maps references
  let googleMap = null;
  let googleMapsPromise = null;
  let googleLandsectOverlay = null;
  let googleParcelPolygons = [];
  let googleParcelMarkers = [];
  let googleUserMarker = null;
  let googleUserAccuracy = null;
  let googleTargetMarker = null;
  let googleDirectionsService = null;
  let googleDirectionsRenderer = null;

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  function showToast(msg, duration = 2800) {
    const el = $('status-toast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add('hidden'), duration);
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function getParcelDisplayInfo(feature, fallbackIdx) {
    const props = feature.properties || {};
    const landno =
      props.landno ||
      props.LANDNO ||
      props.land_no ||
      props['地號'] ||
      props['地段地號'] ||
      props.PARCEL ||
      props.parcel_no ||
      props.name ||
      props.Name ||
      `地塊 #${fallbackIdx + 1}`;
    const sect =
      props.sect ||
      props.SECT ||
      props.section ||
      props['段名'] ||
      props['段小段'] ||
      '';
    const note = props.note || props.description || props['備註'] || '';
    return {
      title: sect ? `${sect} ${landno}` : String(landno),
      shortLabel: String(landno),
      sect: String(sect),
      note: String(note)
    };
  }

  function computeGeometryCenter(geometry) {
    if (!geometry) return null;
    const pts = [];
    const collect = (coords) => {
      if (!Array.isArray(coords)) return;
      if (typeof coords[0] === 'number' && typeof coords[1] === 'number') {
        pts.push([coords[1], coords[0]]); // [lat, lng]
      } else {
        coords.forEach(collect);
      }
    };
    collect(geometry.coordinates);
    if (!pts.length) return null;
    let sumLat = 0;
    let sumLng = 0;
    for (const [lat, lng] of pts) {
      sumLat += lat;
      sumLng += lng;
    }
    return { lat: sumLat / pts.length, lng: sumLng / pts.length };
  }

  function buildParcelIndex(geojson) {
    const items = [];
    if (!geojson || !Array.isArray(geojson.features)) return items;
    geojson.features.forEach((feature, idx) => {
      const center = computeGeometryCenter(feature.geometry);
      if (!center) return;
      const info = getParcelDisplayInfo(feature, idx);
      items.push({
        idx,
        feature,
        center,
        title: info.title,
        shortLabel: info.shortLabel,
        sect: info.sect,
        note: info.note
      });
    });
    return items;
  }

  // Load initial parcel data from localStorage or demo
  function loadInitialParcelData() {
    try {
      const saved = localStorage.getItem(STORAGE_KEYS.customParcels);
      const savedName = localStorage.getItem(STORAGE_KEYS.parcelsSourceName);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed && Array.isArray(parsed.features) && parsed.features.length > 0) {
          state.parcelData = parsed;
          state.parcelSourceName = savedName || '已匯入圖資';
          state.parcelIndex = buildParcelIndex(state.parcelData);
          updateDataStatusUI();
          return;
        }
      }
    } catch {
      // Fallback to demo data
    }
    state.parcelData = DEMO_PARCELS;
    state.parcelSourceName = '示範地號（非官方真實地籍）';
    state.parcelIndex = buildParcelIndex(state.parcelData);
    updateDataStatusUI();
  }

  function updateDataStatusUI() {
    const count = state.parcelIndex.length;
    $('layer-data-status').textContent = `目前載入：${state.parcelSourceName}（${count} 筆）`;
  }

  // Initialize Leaflet Map
  function initLeafletMap() {
    leafletMap = L.map('leaflet-map', {
      center: [24.1619, 120.6413],
      zoom: 17,
      maxZoom: 20,
      zoomControl: true
    });

    leafletBaseLayers = {
      photo2: L.tileLayer(NLSC_TILES.photo2, {
        maxZoom: 20,
        maxNativeZoom: 19,
        attribution: '© 內政部國土測繪中心 PHOTO2'
      }),
      photo_mix: L.tileLayer(NLSC_TILES.photo_mix, {
        maxZoom: 20,
        maxNativeZoom: 19,
        attribution: '© 內政部國土測繪中心 PHOTO_MIX'
      }),
      emap: L.tileLayer(NLSC_TILES.emap, {
        maxZoom: 20,
        maxNativeZoom: 19,
        attribution: '© 內政部國土測繪中心 EMAP'
      })
    };

    leafletLandsectLayer = L.tileLayer(NLSC_TILES.landsect, {
      maxZoom: 20,
      maxNativeZoom: 18,
      opacity: state.landsectOpacity,
      zIndex: 400,
      attribution: 'LANDSECT'
    });

    const initialBase = leafletBaseLayers[state.basemap] ? state.basemap : 'photo2';
    leafletBaseLayers[initialBase].addTo(leafletMap);
    if (state.showLandsect) leafletLandsectLayer.addTo(leafletMap);

    renderLeafletParcels();

    leafletMap.on('click', (e) => {
      const { lat, lng } = e.latlng;
      setTarget({
        lat,
        lng,
        title: '地圖選取位置',
        subtitle: `${lat.toFixed(6)}, ${lng.toFixed(6)}`
      });
    });

    leafletMap.on('dragstart', () => {
      state.autoCenter = false;
    });
  }

  function renderLeafletParcels() {
    if (!leafletMap) return;
    if (leafletParcelLayer) {
      leafletMap.removeLayer(leafletParcelLayer);
      leafletParcelLayer = null;
    }
    if (!state.showParcels || !state.parcelData || !state.parcelData.features.length) return;

    leafletParcelLayer = L.geoJSON(state.parcelData, {
      style: () => ({
        color: '#facc15',
        weight: 2.5,
        opacity: state.parcelOpacity,
        fillColor: '#facc15',
        fillOpacity: Math.max(0.04, state.parcelOpacity * 0.14)
      }),
      pointToLayer: (feature, latlng) =>
        L.circleMarker(latlng, {
          radius: 7,
          color: '#facc15',
          weight: 2,
          fillColor: '#f59e0b',
          fillOpacity: 0.85
        }),
      onEachFeature: (feature, layer) => {
        const idx = state.parcelData.features.indexOf(feature);
        const info = getParcelDisplayInfo(feature, idx);
        const center = computeGeometryCenter(feature.geometry);

        layer.bindTooltip(escapeHtml(info.shortLabel), {
          permanent: state.parcelData.features.length <= 60,
          direction: 'center',
          className: 'parcel-label'
        });

        layer.on('click', (ev) => {
          L.DomEvent.stopPropagation(ev);
          const targetLatLng = center || { lat: ev.latlng.lat, lng: ev.latlng.lng };
          setTarget({
            lat: targetLatLng.lat,
            lng: targetLatLng.lng,
            title: info.title,
            subtitle: info.note || `${targetLatLng.lat.toFixed(6)}, ${targetLatLng.lng.toFixed(6)}`
          });
        });
      }
    }).addTo(leafletMap);
  }

  // Dynamic Google Maps API loader
  function loadGoogleMapsApi(apiKey) {
    if (window.google && window.google.maps) {
      return Promise.resolve(window.google.maps);
    }
    if (googleMapsPromise) return googleMapsPromise;

    googleMapsPromise = new Promise((resolve, reject) => {
      const cbName = '__parcelNavGoogleInit';
      window[cbName] = () => {
        delete window[cbName];
        resolve(window.google.maps);
      };
      const script = document.createElement('script');
      script.src = `https://maps.googleapis.com/maps/api/js?key=${encodeURIComponent(apiKey)}&language=zh-TW&region=TW&callback=${cbName}`;
      script.async = true;
      script.defer = true;
      script.onerror = () => {
        googleMapsPromise = null;
        reject(new Error('Google Maps API 載入失敗，請檢查金鑰與網路'));
      };
      document.head.appendChild(script);
    });
    return googleMapsPromise;
  }

  async function ensureGoogleMapReady() {
    if (!state.googleApiKey) {
      $('google-key-hint').classList.remove('hidden');
      showToast('請先在「設定」填入 Google Maps API Key');
      return false;
    }
    $('google-key-hint').classList.add('hidden');

    try {
      const gmaps = await loadGoogleMapsApi(state.googleApiKey);
      if (!googleMap) {
        const center = leafletMap
          ? { lat: leafletMap.getCenter().lat, lng: leafletMap.getCenter().lng }
          : { lat: 24.1619, lng: 120.6413 };
        const zoom = leafletMap ? leafletMap.getZoom() : 17;

        googleMap = new gmaps.Map($('google-map'), {
          center,
          zoom,
          mapTypeId: state.basemap === 'google_roadmap' ? 'roadmap' : 'hybrid',
          disableDefaultUI: true,
          zoomControl: true,
          gestureHandling: 'greedy'
        });

        googleDirectionsService = new gmaps.DirectionsService();
        googleDirectionsRenderer = new gmaps.DirectionsRenderer({
          map: googleMap,
          suppressMarkers: false,
          polylineOptions: {
            strokeColor: '#2563eb',
            strokeOpacity: 0.92,
            strokeWeight: 6
          }
        });

        googleLandsectOverlay = new gmaps.ImageMapType({
          getTileUrl: (coord, z) => {
            if (z > 18) return '';
            return `https://wmts.nlsc.gov.tw/wmts/LANDSECT/default/GoogleMapsCompatible/${z}/${coord.y}/${coord.x}`;
          },
          tileSize: new gmaps.Size(256, 256),
          maxZoom: 18,
          opacity: state.landsectOpacity,
          name: 'LANDSECT'
        });

        if (state.showLandsect) {
          googleMap.overlayMapTypes.insertAt(0, googleLandsectOverlay);
        }

        googleMap.addListener('click', (e) => {
          const lat = e.latLng.lat();
          const lng = e.latLng.lng();
          setTarget({
            lat,
            lng,
            title: '地圖選取位置',
            subtitle: `${lat.toFixed(6)}, ${lng.toFixed(6)}`
          });
        });

        googleMap.addListener('dragstart', () => {
          state.autoCenter = false;
        });

        renderGoogleParcels();
      }
      return true;
    } catch (err) {
      showToast(err.message || '無法載入 Google Maps');
      return false;
    }
  }

  function clearGoogleParcels() {
    googleParcelPolygons.forEach((p) => p.setMap(null));
    googleParcelMarkers.forEach((m) => m.setMap(null));
    googleParcelPolygons = [];
    googleParcelMarkers = [];
  }

  function renderGoogleParcels() {
    if (!googleMap || !(window.google && window.google.maps)) return;
    clearGoogleParcels();
    if (!state.showParcels || !state.parcelData || !state.parcelData.features.length) return;

    const gmaps = window.google.maps;
    state.parcelData.features.forEach((feature, idx) => {
      const info = getParcelDisplayInfo(feature, idx);
      const center = computeGeometryCenter(feature.geometry);
      const geom = feature.geometry;
      if (!geom) return;

      const addRingPolygon = (rings) => {
        const paths = rings.map((ring) => ring.map(([lng, lat]) => ({ lat, lng })));
        const poly = new gmaps.Polygon({
          paths,
          strokeColor: '#facc15',
          strokeOpacity: state.parcelOpacity,
          strokeWeight: 2.5,
          fillColor: '#facc15',
          fillOpacity: Math.max(0.04, state.parcelOpacity * 0.14),
          map: googleMap
        });
        poly.addListener('click', () => {
          if (center) {
            setTarget({
              lat: center.lat,
              lng: center.lng,
              title: info.title,
              subtitle: info.note || `${center.lat.toFixed(6)}, ${center.lng.toFixed(6)}`
            });
          }
        });
        googleParcelPolygons.push(poly);
      };

      if (geom.type === 'Polygon') {
        addRingPolygon(geom.coordinates);
      } else if (geom.type === 'MultiPolygon') {
        geom.coordinates.forEach(addRingPolygon);
      }

      if (center && state.parcelData.features.length <= 60) {
        const marker = new gmaps.Marker({
          position: center,
          map: googleMap,
          label: {
            text: info.shortLabel,
            color: '#fef08a',
            fontSize: '12px',
            fontWeight: '700'
          },
          icon: {
            path: gmaps.SymbolPath.CIRCLE,
            scale: 0
          }
        });
        marker.addListener('click', () => {
          setTarget({
            lat: center.lat,
            lng: center.lng,
            title: info.title,
            subtitle: info.note || `${center.lat.toFixed(6)}, ${center.lng.toFixed(6)}`
          });
        });
        googleParcelMarkers.push(marker);
      }
    });
  }

  function updateGoogleLandsectOverlay() {
    if (!googleMap || !googleLandsectOverlay) return;
    googleLandsectOverlay.setOpacity(state.landsectOpacity);
    const hasLayer = googleMap.overlayMapTypes.getLength() > 0;
    if (state.showLandsect && !hasLayer) {
      googleMap.overlayMapTypes.insertAt(0, googleLandsectOverlay);
    } else if (!state.showLandsect && hasLayer) {
      googleMap.overlayMapTypes.clear();
    }
  }

  // Switch Basemap (Leaflet NLSC or Google Maps)
  async function setBasemap(basemapId) {
    const isGoogle = basemapId === 'google_hybrid' || basemapId === 'google_roadmap';

    if (isGoogle) {
      const ok = await ensureGoogleMapReady();
      if (!ok) return;

      const prevCenter = leafletMap ? leafletMap.getCenter() : null;
      const prevZoom = leafletMap ? leafletMap.getZoom() : null;
      if (state.engine === 'leaflet' && prevCenter) {
        googleMap.setCenter({ lat: prevCenter.lat, lng: prevCenter.lng });
        googleMap.setZoom(prevZoom);
      }

      state.engine = 'google';
      state.basemap = basemapId;
      googleMap.setMapTypeId(basemapId === 'google_roadmap' ? 'roadmap' : 'hybrid');

      $('leaflet-map').classList.add('hidden');
      $('google-map').classList.remove('hidden');
      updateGoogleLandsectOverlay();
      renderGoogleParcels();
      syncMarkersToActiveEngine();
      updateNavigationControls();
    } else {
      const prevCenter = state.engine === 'google' && googleMap ? googleMap.getCenter() : null;
      const prevZoom = state.engine === 'google' && googleMap ? googleMap.getZoom() : null;

      state.engine = 'leaflet';
      state.basemap = basemapId;

      Object.values(leafletBaseLayers).forEach((l) => {
        if (leafletMap.hasLayer(l)) leafletMap.removeLayer(l);
      });
      leafletBaseLayers[basemapId].addTo(leafletMap);

      $('google-map').classList.add('hidden');
      $('leaflet-map').classList.remove('hidden');
      leafletMap.invalidateSize();

      if (prevCenter) {
        leafletMap.setView([prevCenter.lat(), prevCenter.lng()], prevZoom);
      }
      syncMarkersToActiveEngine();
      updateNavigationControls();
    }

    localStorage.setItem(STORAGE_KEYS.basemap, basemapId);
    document.querySelectorAll('[data-basemap]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.basemap === basemapId);
    });
  }

  function syncMarkersToActiveEngine() {
    if (state.currentPos) updateUserPositionMarker(state.currentPos);
    if (state.target) updateTargetMarker(state.target);
  }

  function updateUserPositionMarker(pos) {
    const { lat, lng, accuracy } = pos;

    // Leaflet
    if (leafletMap) {
      if (!leafletUserMarker) {
        leafletUserMarker = L.circleMarker([lat, lng], {
          radius: 8,
          color: '#ffffff',
          weight: 3,
          fillColor: '#2563eb',
          fillOpacity: 1
        }).addTo(leafletMap);
        leafletUserAccuracy = L.circle([lat, lng], {
          radius: accuracy || 15,
          color: '#38bdf8',
          weight: 1.5,
          fillColor: '#38bdf8',
          fillOpacity: 0.16
        }).addTo(leafletMap);
      } else {
        leafletUserMarker.setLatLng([lat, lng]);
        leafletUserAccuracy.setLatLng([lat, lng]);
        leafletUserAccuracy.setRadius(accuracy || 15);
      }
    }

    // Google Maps
    if (googleMap && window.google && window.google.maps) {
      const gmaps = window.google.maps;
      const latlng = { lat, lng };
      if (!googleUserMarker) {
        googleUserMarker = new gmaps.Marker({
          position: latlng,
          map: googleMap,
          icon: {
            path: gmaps.SymbolPath.CIRCLE,
            scale: 8,
            fillColor: '#2563eb',
            fillOpacity: 1,
            strokeColor: '#ffffff',
            strokeWeight: 3
          },
          zIndex: 999
        });
        googleUserAccuracy = new gmaps.Circle({
          map: googleMap,
          center: latlng,
          radius: accuracy || 15,
          strokeColor: '#38bdf8',
          strokeOpacity: 0.7,
          strokeWeight: 1.5,
          fillColor: '#38bdf8',
          fillOpacity: 0.16
        });
      } else {
        googleUserMarker.setPosition(latlng);
        googleUserAccuracy.setCenter(latlng);
        googleUserAccuracy.setRadius(accuracy || 15);
      }
    }
  }

  function updateTargetMarker(target) {
    const { lat, lng } = target;
    if (leafletMap) {
      if (leafletTargetMarker) leafletMap.removeLayer(leafletTargetMarker);
      leafletTargetMarker = L.marker([lat, lng]).addTo(leafletMap);
    }
    if (googleMap && window.google && window.google.maps) {
      if (googleTargetMarker) googleTargetMarker.setMap(null);
      googleTargetMarker = new window.google.maps.Marker({
        position: { lat, lng },
        map: googleMap,
        title: target.title
      });
    }
  }

  function panTo(lat, lng, zoom) {
    if (state.engine === 'google' && googleMap) {
      googleMap.panTo({ lat, lng });
      if (zoom) googleMap.setZoom(zoom);
    } else if (leafletMap) {
      leafletMap.setView([lat, lng], zoom || Math.max(leafletMap.getZoom(), 17), {
        animate: true
      });
    }
  }

  function setTarget(target) {
    state.target = target;
    updateTargetMarker(target);

    $('nav-empty-state').classList.add('hidden');
    $('nav-target-state').classList.remove('hidden');
    $('target-title').textContent = target.title;
    $('target-meta').textContent = target.subtitle;
    $('google-route-summary').classList.add('hidden');

    if (googleDirectionsRenderer) {
      googleDirectionsRenderer.set('directions', null);
    }

    updateNavigationControls();
  }

  function clearTarget() {
    state.target = null;
    if (leafletTargetMarker && leafletMap) {
      leafletMap.removeLayer(leafletTargetMarker);
      leafletTargetMarker = null;
    }
    if (googleTargetMarker) {
      googleTargetMarker.setMap(null);
      googleTargetMarker = null;
    }
    if (googleDirectionsRenderer) {
      googleDirectionsRenderer.set('directions', null);
    }
    $('nav-target-state').classList.add('hidden');
    $('nav-empty-state').classList.remove('hidden');
    $('google-route-summary').classList.add('hidden');
  }

  function updateNavigationControls() {
    const canPreviewInApp = Boolean(state.googleApiKey && state.engine === 'google' && state.target);
    $('preview-route-btn').classList.toggle('hidden', !canPreviewInApp);
  }

  // Build official Google Maps road navigation URL
  function openGoogleMapsNavigation() {
    if (!state.target) {
      showToast('請先點選或搜尋目的地');
      return;
    }
    const params = new URLSearchParams({
      api: '1',
      destination: `${state.target.lat},${state.target.lng}`,
      travelmode: state.travelMode,
      dir_action: 'navigate'
    });
    if (state.currentPos) {
      params.set('origin', `${state.currentPos.lat},${state.currentPos.lng}`);
    }
    const url = `https://www.google.com/maps/dir/?${params.toString()}`;
    window.open(url, '_blank', 'noopener,noreferrer');
  }

  // In-app Google road route preview (only when Google Maps API Key is active)
  function previewGoogleRoadRoute() {
    if (!state.target) return;
    if (!googleDirectionsService || !googleDirectionsRenderer || !window.google?.maps) {
      showToast('請先切換至 Google 底圖並設定 API Key');
      return;
    }
    if (!state.currentPos) {
      showToast('請先點擊右下角定位按鈕取得目前位置');
      startGeolocation();
      return;
    }

    const modeMap = {
      driving: window.google.maps.TravelMode.DRIVING,
      'two-wheeler': window.google.maps.TravelMode.TWO_WHEELER || window.google.maps.TravelMode.DRIVING,
      walking: window.google.maps.TravelMode.WALKING
    };

    const summaryEl = $('google-route-summary');
    summaryEl.classList.remove('hidden');
    $('route-distance').textContent = '規劃道路路線中…';
    $('route-duration').textContent = '';

    googleDirectionsService.route(
      {
        origin: { lat: state.currentPos.lat, lng: state.currentPos.lng },
        destination: { lat: state.target.lat, lng: state.target.lng },
        travelMode: modeMap[state.travelMode] || window.google.maps.TravelMode.DRIVING
      },
      (result, status) => {
        if (status === 'OK' && result.routes?.length) {
          googleDirectionsRenderer.setDirections(result);
          const leg = result.routes[0].legs[0];
          $('route-distance').textContent = `道路距離 ${leg.distance?.text || '—'}`;
          $('route-duration').textContent = leg.duration?.text || '—';
        } else if (state.travelMode === 'two-wheeler' && status === 'INVALID_REQUEST') {
          // Fallback note if region API doesn't support two-wheeler
          showToast('此區內嵌路線僅支援開車/步行，請按「開啟 Google Maps 道路導航」');
          summaryEl.classList.add('hidden');
        } else {
          showToast(`無法規劃路線 (${status})，建議直接開啟 Google Maps App`);
          summaryEl.classList.add('hidden');
        }
      }
    );
  }

  // GPS Geolocation
  function setGpsBadge(kind, text) {
    const badge = $('gps-badge');
    badge.className = `badge badge-${kind}`;
    badge.textContent = text;
  }

  function startGeolocation() {
    if (!navigator.geolocation) {
      setGpsBadge('error', '裝置不支援定位');
      showToast('此瀏覽器不支援 GPS 定位');
      return;
    }

    state.autoCenter = true;
    $('locate-btn').classList.add('active');
    setGpsBadge('idle', '定位中…');

    if (state.watchId !== null) {
      if (state.currentPos) {
        panTo(state.currentPos.lat, state.currentPos.lng, 18);
        setGpsBadge('active', `誤差 ±${Math.round(state.currentPos.accuracy)}m`);
      }
      return;
    }

    state.watchId = navigator.geolocation.watchPosition(
      (pos) => {
        const current = {
          lat: pos.coords.latitude,
          lng: pos.coords.longitude,
          accuracy: pos.coords.accuracy || 15
        };
        state.currentPos = current;
        updateUserPositionMarker(current);
        setGpsBadge('active', `誤差 ±${Math.round(current.accuracy)}m`);

        if (state.autoCenter) {
          panTo(current.lat, current.lng, 18);
          state.autoCenter = false;
        }
      },
      (err) => {
        state.watchId = null;
        $('locate-btn').classList.remove('active');
        setGpsBadge('error', '定位失敗');
        if (err.code === 1) {
          showToast('已拒絕定位權限，請於瀏覽器設定允許位置存取');
        } else if (!window.isSecureContext) {
          showToast('手機定位需要 HTTPS 網址環境才能開啟');
        } else {
          showToast('無法取得 GPS 位置，請確認手機已開啟定位');
        }
      },
      {
        enableHighAccuracy: true,
        maximumAge: 3000,
        timeout: 15000
      }
    );
  }

  // KML -> GeoJSON lightweight converter
  function parseKmlToGeoJson(kmlText) {
    const parser = new DOMParser();
    const doc = parser.parseFromString(kmlText, 'application/xml');
    if (doc.querySelector('parsererror')) {
      throw new Error('KML 格式解析失敗');
    }

    const placemarks = Array.from(doc.getElementsByTagName('Placemark'));
    const features = [];

    const parseCoords = (text) =>
      text
        .trim()
        .split(/\s+/)
        .map((tuple) => tuple.split(',').map(Number))
        .filter((arr) => arr.length >= 2 && Number.isFinite(arr[0]) && Number.isFinite(arr[1]))
        .map(([lng, lat]) => [lng, lat]);

    for (const pm of placemarks) {
      const props = {};
      const nameEl = pm.getElementsByTagName('name')[0];
      const descEl = pm.getElementsByTagName('description')[0];
      if (nameEl) props.name = nameEl.textContent.trim();
      if (descEl) props.note = descEl.textContent.trim().replace(/<[^>]+>/g, '');

      for (const sd of pm.getElementsByTagName('SimpleData')) {
        const key = sd.getAttribute('name');
        if (key) props[key] = sd.textContent.trim();
      }
      for (const d of pm.getElementsByTagName('Data')) {
        const key = d.getAttribute('name');
        const val = d.getElementsByTagName('value')[0];
        if (key && val) props[key] = val.textContent.trim();
      }

      const polygons = Array.from(pm.getElementsByTagName('Polygon'));
      const points = Array.from(pm.getElementsByTagName('Point'));

      if (polygons.length === 1) {
        const coordEl = polygons[0].getElementsByTagName('coordinates')[0];
        if (coordEl) {
          const ring = parseCoords(coordEl.textContent);
          if (ring.length >= 3) {
            features.push({
              type: 'Feature',
              properties: props,
              geometry: { type: 'Polygon', coordinates: [ring] }
            });
          }
        }
      } else if (polygons.length > 1) {
        const multi = [];
        for (const poly of polygons) {
          const coordEl = poly.getElementsByTagName('coordinates')[0];
          if (coordEl) {
            const ring = parseCoords(coordEl.textContent);
            if (ring.length >= 3) multi.push([ring]);
          }
        }
        if (multi.length) {
          features.push({
            type: 'Feature',
            properties: props,
            geometry: { type: 'MultiPolygon', coordinates: multi }
          });
        }
      } else if (points.length) {
        const coordEl = points[0].getElementsByTagName('coordinates')[0];
        if (coordEl) {
          const coords = parseCoords(coordEl.textContent);
          if (coords.length) {
            features.push({
              type: 'Feature',
              properties: props,
              geometry: { type: 'Point', coordinates: coords[0] }
            });
          }
        }
      }
    }

    if (!features.length) {
      throw new Error('KML 中找不到可繪製的地塊或點位');
    }
    return { type: 'FeatureCollection', features };
  }

  async function handleParcelFileImport(file) {
    if (!file) return;
    try {
      const text = await file.text();
      let geojson = null;

      if (file.name.toLowerCase().endsWith('.kml')) {
        geojson = parseKmlToGeoJson(text);
      } else {
        const parsed = JSON.parse(text);
        if (parsed.type === 'FeatureCollection' && Array.isArray(parsed.features)) {
          geojson = parsed;
        } else if (parsed.type === 'Feature') {
          geojson = { type: 'FeatureCollection', features: [parsed] };
        } else {
          throw new Error('請匯入標準 GeoJSON 或 KML 檔案');
        }
      }

      if (!geojson.features.length) {
        throw new Error('檔案中沒有任何圖徵資料');
      }

      state.parcelData = geojson;
      state.parcelSourceName = file.name;
      state.parcelIndex = buildParcelIndex(geojson);

      try {
        localStorage.setItem(STORAGE_KEYS.customParcels, JSON.stringify(geojson));
        localStorage.setItem(STORAGE_KEYS.parcelsSourceName, file.name);
      } catch {
        // Ignore quota exceeded for large files; still keep in memory
      }

      renderLeafletParcels();
      renderGoogleParcels();
      updateDataStatusUI();

      // Fit view to imported data
      const first = state.parcelIndex[0];
      if (state.engine === 'leaflet' && leafletParcelLayer) {
        const bounds = leafletParcelLayer.getBounds();
        if (bounds.isValid()) leafletMap.fitBounds(bounds, { padding: [36, 36] });
      } else if (first) {
        panTo(first.center.lat, first.center.lng, 17);
      }

      showToast(`已匯入 ${file.name}（共 ${state.parcelIndex.length} 筆）`);
      $('settings-modal').classList.add('hidden');
    } catch (err) {
      showToast(err.message || '匯入檔案失敗');
    }
  }

  // Search parcels or coordinates
  function parseCoordinatesInput(text) {
    const match = text.trim().match(/^(-?\d{1,2}\.\d+)\s*[,\s]\s*(-?\d{1,3}\.\d+)$/);
    if (!match) return null;
    const lat = Number(match[1]);
    const lng = Number(match[2]);
    if (lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180) {
      return { lat, lng };
    }
    return null;
  }

  function renderSearchResults(query) {
    const box = $('search-results');
    const clearBtn = $('clear-search-btn');
    const trimmed = query.trim();

    clearBtn.classList.toggle('hidden', !trimmed);
    if (!trimmed) {
      box.classList.add('hidden');
      box.innerHTML = '';
      return;
    }

    const htmlItems = [];
    const coord = parseCoordinatesInput(trimmed);
    if (coord) {
      htmlItems.push(`
        <button class="search-item" type="button" data-coord="${coord.lat},${coord.lng}">
          <span class="search-item-title">定位到座標：${coord.lat.toFixed(6)}, ${coord.lng.toFixed(6)}</span>
          <span class="search-item-sub">設定為 Google 道路導航目的地</span>
        </button>
      `);
    }

    const q = trimmed.toLowerCase();
    const matches = state.parcelIndex
      .filter((item) => item.title.toLowerCase().includes(q) || item.shortLabel.toLowerCase().includes(q) || item.note.toLowerCase().includes(q))
      .slice(0, 12);

    for (const m of matches) {
      htmlItems.push(`
        <button class="search-item" type="button" data-parcel-idx="${m.idx}">
          <span class="search-item-title">${escapeHtml(m.title)}</span>
          <span class="search-item-sub">${escapeHtml(m.note || `${m.center.lat.toFixed(6)}, ${m.center.lng.toFixed(6)}`)}</span>
        </button>
      `);
    }

    if (!htmlItems.length) {
      box.innerHTML = `<div class="search-item"><span class="search-item-sub">找不到符合「${escapeHtml(trimmed)}」的地號。可匯入 KML/GeoJSON，或直接輸入經緯度。</span></div>`;
    } else {
      box.innerHTML = htmlItems.join('');
    }
    box.classList.remove('hidden');
  }

  function bindEvents() {
    // Search
    const searchInput = $('parcel-search');
    searchInput.addEventListener('input', (e) => renderSearchResults(e.target.value));
    searchInput.addEventListener('focus', (e) => {
      if (e.target.value.trim()) renderSearchResults(e.target.value);
    });

    $('clear-search-btn').addEventListener('click', () => {
      searchInput.value = '';
      renderSearchResults('');
    });

    $('search-results').addEventListener('click', (e) => {
      const item = e.target.closest('.search-item');
      if (!item) return;

      if (item.dataset.coord) {
        const [lat, lng] = item.dataset.coord.split(',').map(Number);
        panTo(lat, lng, 18);
        setTarget({
          lat,
          lng,
          title: '輸入座標目的地',
          subtitle: `${lat.toFixed(6)}, ${lng.toFixed(6)}`
        });
      } else if (item.dataset.parcelIdx !== undefined) {
        const idx = Number(item.dataset.parcelIdx);
        const found = state.parcelIndex.find((p) => p.idx === idx);
        if (found) {
          panTo(found.center.lat, found.center.lng, 18);
          setTarget({
            lat: found.center.lat,
            lng: found.center.lng,
            title: found.title,
            subtitle: found.note || `${found.center.lat.toFixed(6)}, ${found.center.lng.toFixed(6)}`
          });
        }
      }
      $('search-results').classList.add('hidden');
      searchInput.blur();
    });

    // Floating controls
    $('locate-btn').addEventListener('click', startGeolocation);
    $('layers-btn').addEventListener('click', () => $('layers-panel').classList.toggle('hidden'));
    $('close-layers-btn').addEventListener('click', () => $('layers-panel').classList.add('hidden'));

    // Basemap switching
    document.querySelectorAll('[data-basemap]').forEach((btn) => {
      btn.addEventListener('click', () => setBasemap(btn.dataset.basemap));
    });

    // Overlay toggles & opacity sliders
    $('toggle-landsect').addEventListener('change', (e) => {
      state.showLandsect = e.target.checked;
      if (leafletMap) {
        if (state.showLandsect) leafletLandsectLayer.addTo(leafletMap);
        else leafletMap.removeLayer(leafletLandsectLayer);
      }
      updateGoogleLandsectOverlay();
    });

    $('landsect-opacity').addEventListener('input', (e) => {
      state.landsectOpacity = Number(e.target.value);
      $('landsect-opacity-val').textContent = `${Math.round(state.landsectOpacity * 100)}%`;
      if (leafletLandsectLayer) leafletLandsectLayer.setOpacity(state.landsectOpacity);
      if (googleLandsectOverlay) googleLandsectOverlay.setOpacity(state.landsectOpacity);
    });

    $('toggle-parcels').addEventListener('change', (e) => {
      state.showParcels = e.target.checked;
      renderLeafletParcels();
      renderGoogleParcels();
    });

    $('parcel-opacity').addEventListener('input', (e) => {
      state.parcelOpacity = Number(e.target.value);
      $('parcel-opacity-val').textContent = `${Math.round(state.parcelOpacity * 100)}%`;
      renderLeafletParcels();
      renderGoogleParcels();
    });

    // File imports
    $('quick-file-input').addEventListener('change', (e) => {
      handleParcelFileImport(e.target.files?.[0]);
      e.target.value = '';
    });
    $('settings-file-input').addEventListener('change', (e) => {
      handleParcelFileImport(e.target.files?.[0]);
      e.target.value = '';
    });

    // Navigation controls
    document.querySelectorAll('[data-mode]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.mode === state.travelMode);
      btn.addEventListener('click', () => {
        state.travelMode = btn.dataset.mode;
        localStorage.setItem(STORAGE_KEYS.travelMode, state.travelMode);
        document.querySelectorAll('[data-mode]').forEach((b) => {
          b.classList.toggle('active', b.dataset.mode === state.travelMode);
        });
      });
    });

    $('clear-target-btn').addEventListener('click', clearTarget);
    $('google-nav-btn').addEventListener('click', openGoogleMapsNavigation);
    $('preview-route-btn').addEventListener('click', previewGoogleRoadRoute);

    // Settings modal
    $('settings-btn').addEventListener('click', () => {
      $('google-api-key-input').value = state.googleApiKey;
      $('settings-modal').classList.remove('hidden');
    });
    $('close-settings-btn').addEventListener('click', () => $('settings-modal').classList.add('hidden'));
    $('settings-modal').addEventListener('click', (e) => {
      if (e.target === $('settings-modal')) $('settings-modal').classList.add('hidden');
    });

    $('save-google-key-btn').addEventListener('click', async () => {
      const key = $('google-api-key-input').value.trim();
      if (!key) {
        showToast('請輸入有效的 Google Maps API Key');
        return;
      }
      state.googleApiKey = key;
      localStorage.setItem(STORAGE_KEYS.googleApiKey, key);
      googleMapsPromise = null;
      showToast('已儲存金鑰，正在啟用 Google 地圖…');
      await setBasemap('google_hybrid');
      $('settings-modal').classList.add('hidden');
    });

    $('clear-google-key-btn').addEventListener('click', () => {
      state.googleApiKey = '';
      localStorage.removeItem(STORAGE_KEYS.googleApiKey);
      $('google-api-key-input').value = '';
      if (state.engine === 'google') setBasemap('photo2');
      showToast('已清除 Google Maps API Key');
    });

    $('reset-demo-btn').addEventListener('click', () => {
      localStorage.removeItem(STORAGE_KEYS.customParcels);
      localStorage.removeItem(STORAGE_KEYS.parcelsSourceName);
      state.parcelData = DEMO_PARCELS;
      state.parcelSourceName = '示範地號（非官方真實地籍）';
      state.parcelIndex = buildParcelIndex(DEMO_PARCELS);
      renderLeafletParcels();
      renderGoogleParcels();
      updateDataStatusUI();
      panTo(24.1619, 120.6413, 17);
      showToast('已重新載入示範地號');
    });

    $('clear-parcels-btn').addEventListener('click', () => {
      localStorage.removeItem(STORAGE_KEYS.customParcels);
      localStorage.removeItem(STORAGE_KEYS.parcelsSourceName);
      state.parcelData = { type: 'FeatureCollection', features: [] };
      state.parcelSourceName = '未載入地籍圖資';
      state.parcelIndex = [];
      renderLeafletParcels();
      renderGoogleParcels();
      updateDataStatusUI();
      showToast('已清除地籍圖層');
    });
  }

  function registerServiceWorker() {
    if ('serviceWorker' in navigator && location.protocol !== 'file:') {
      navigator.serviceWorker.register('./sw.js').catch(() => {});
    }
  }

  function init() {
    loadInitialParcelData();
    initLeafletMap();
    bindEvents();

    // Sync active basemap chip; if previously set to Google with a saved key, restore it
    const savedBasemap = state.basemap;
    if ((savedBasemap === 'google_hybrid' || savedBasemap === 'google_roadmap') && state.googleApiKey) {
      setBasemap(savedBasemap);
    } else if (!leafletBaseLayers[savedBasemap]) {
      setBasemap('photo2');
    } else {
      document.querySelectorAll('[data-basemap]').forEach((btn) => {
        btn.classList.toggle('active', btn.dataset.basemap === savedBasemap);
      });
    }

    registerServiceWorker();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
