(() => {
  "use strict";

  const state = {
    catalog: null,
    adminCatalog: null,
    dropzone: null,
    toolbox: null,
    liveBundles: [],
    activeLiveBundle: null,
    rustdeskConfig: null,
    teamviewerHost: null,
    activeTab: "deploy",
    clients: [],
    networkDevices: [],
    deviceSearch: "",
    selectedMac: "",
    selectedDeviceIsInfra: false,
    selectedOsId: "win11-ltsc-2024",
    selectedApps: new Set(["7zip"]),
    accounts: [
      { username: "marel-admin", role: "admin", password: "", require_password_change: false }
    ],
    pendingSubmitPayload: null,
    presetEditId: "",
  };

  const el = {
    healthDot: document.getElementById("healthDot"),
    healthSummary: document.getElementById("healthSummary"),
    winpeStatusPill: document.getElementById("winpeStatusPill"),
    winpeManageStatusText: document.getElementById("winpeManageStatusText"),
    cacheSummary: document.getElementById("cacheSummary"),
    refreshAllBtn: document.getElementById("refreshAllBtn"),
    alertBanner: document.getElementById("alertBanner"),
    deviceSearchInput: document.getElementById("deviceSearchInput"),
    refreshNetworkBtn: document.getElementById("refreshNetworkBtn"),
    networkDevicesCount: document.getElementById("networkDevicesCount"),
    networkDevicesList: document.getElementById("networkDevicesList"),
    infraWarningBanner: document.getElementById("infraWarningBanner"),
    macInput: document.getElementById("macInput"),
    newClientBtn: document.getElementById("newClientBtn"),
    clientsCount: document.getElementById("clientsCount"),
    clientsList: document.getElementById("clientsList"),
    selectedMacBadge: document.getElementById("selectedMacBadge"),
    osCatalogContainer: document.getElementById("osCatalogContainer"),
    tpmBypassRow: document.getElementById("tpmBypassRow"),
    tpmBypassInput: document.getElementById("tpmBypassInput"),
    windowsAccountsSection: document.getElementById("windowsAccountsSection"),
    windowsAppsSection: document.getElementById("windowsAppsSection"),
    windowsModeGrid: document.getElementById("windowsModeGrid"),
    deployModeCard: document.getElementById("deployModeCard"),
    deployModeRadio: document.getElementById("deployModeRadio"),
    bootItemInfoBox: document.getElementById("bootItemInfoBox"),
    submitJobBtn: document.getElementById("submitJobBtn"),
    hostnameInput: document.getElementById("hostnameInput"),
    accountsContainer: document.getElementById("accountsContainer"),
    addAccountBtn: document.getElementById("addAccountBtn"),
    presetsContainer: document.getElementById("presetsContainer"),
    appsContainer: document.getElementById("appsContainer"),
    allowWingetInput: document.getElementById("allowWingetInput"),
    createToolboxShortcutInput: document.getElementById("createToolboxShortcutInput"),
    toolboxShortcutUrlHint: document.getElementById("toolboxShortcutUrlHint"),
    autoBootInput: document.getElementById("autoBootInput"),
    notesInput: document.getElementById("notesInput"),
    jobForm: document.getElementById("jobForm"),
    createLiveBundleBtn: document.getElementById("createLiveBundleBtn"),
    liveActiveBox: document.getElementById("liveActiveBox"),
    livePinDisplay: document.getElementById("livePinDisplay"),
    livePinExpiry: document.getElementById("livePinExpiry"),
    liveRunCommandInput: document.getElementById("liveRunCommandInput"),
    copyLiveCmdBtn: document.getElementById("copyLiveCmdBtn"),
    downloadLiveCmdLink: document.getElementById("downloadLiveCmdLink"),
    liveBundlesList: document.getElementById("liveBundlesList"),
    eventsCount: document.getElementById("eventsCount"),
    eventsList: document.getElementById("eventsList"),
    confirmDialog: document.getElementById("confirmDeployDialog"),
    confirmText: document.getElementById("confirmDeployText"),
    cancelConfirmBtn: document.getElementById("cancelConfirmBtn"),
    proceedConfirmBtn: document.getElementById("proceedConfirmBtn"),
    tabDeployBtn: document.getElementById("tabDeployBtn"),
    tabManageBtn: document.getElementById("tabManageBtn"),
    deployTabPanel: document.getElementById("deployTabPanel"),
    manageTabPanel: document.getElementById("manageTabPanel"),
    dropzoneDiskInfo: document.getElementById("dropzoneDiskInfo"),
    isoFileInput: document.getElementById("isoFileInput"),
    uploadIsoBtn: document.getElementById("uploadIsoBtn"),
    isoUploadProgressWrap: document.getElementById("isoUploadProgressWrap"),
    isoUploadProgressBar: document.getElementById("isoUploadProgressBar"),
    isoUploadProgressText: document.getElementById("isoUploadProgressText"),
    refreshDropzoneBtn: document.getElementById("refreshDropzoneBtn"),
    dropzoneList: document.getElementById("dropzoneList"),
    isoWizardBox: document.getElementById("isoWizardBox"),
    isoWizardTitle: document.getElementById("isoWizardTitle"),
    isoWizardBody: document.getElementById("isoWizardBody"),
    closeWizardBtn: document.getElementById("closeWizardBtn"),
    isoTaskStatusBox: document.getElementById("isoTaskStatusBox"),
    isoTaskBar: document.getElementById("isoTaskBar"),
    isoTaskMsg: document.getElementById("isoTaskMsg"),
    manageOsContainer: document.getElementById("manageOsContainer"),
    manageAppsCount: document.getElementById("manageAppsCount"),
    addAppForm: document.getElementById("addAppForm"),
    newAppName: document.getElementById("newAppName"),
    newAppId: document.getElementById("newAppId"),
    newAppCat: document.getElementById("newAppCat"),
    newAppSilentArgs: document.getElementById("newAppSilentArgs"),
    newAppWingetId: document.getElementById("newAppWingetId"),
    newAppFile: document.getElementById("newAppFile"),
    rustdeskStatusText: document.getElementById("rustdeskStatusText"),
    rustdeskFileInput: document.getElementById("rustdeskFileInput"),
    uploadRustdeskBtn: document.getElementById("uploadRustdeskBtn"),
    deleteRustdeskBtn: document.getElementById("deleteRustdeskBtn"),
    tvHostStatusText: document.getElementById("tvHostStatusText"),
    tvHostForm: document.getElementById("tvHostForm"),
    tvCustomConfigIdInput: document.getElementById("tvCustomConfigIdInput"),
    tvAssignmentIdInput: document.getElementById("tvAssignmentIdInput"),
    tvAliasTemplateInput: document.getElementById("tvAliasTemplateInput"),
    tvMsiFileInput: document.getElementById("tvMsiFileInput"),
    deleteTvHostBtn: document.getElementById("deleteTvHostBtn"),
    presetForm: document.getElementById("presetForm"),
    presetIdInput: document.getElementById("presetIdInput"),
    presetNameInput: document.getElementById("presetNameInput"),
    presetDescInput: document.getElementById("presetDescInput"),
    presetAppsPicker: document.getElementById("presetAppsPicker"),
    resetPresetFormBtn: document.getElementById("resetPresetFormBtn"),
    managePresetsList: document.getElementById("managePresetsList"),
    manageAppsList: document.getElementById("manageAppsList"),
    toolboxDirLink: document.getElementById("toolboxDirLink"),
    toolboxFileInput: document.getElementById("toolboxFileInput"),
    uploadToolboxBtn: document.getElementById("uploadToolboxBtn"),
    refreshToolboxBtn: document.getElementById("refreshToolboxBtn"),
    toolboxFilesList: document.getElementById("toolboxFilesList"),
  };

  function showAlert(msg, kind = "success") {
    el.alertBanner.textContent = msg;
    el.alertBanner.className = `alert ${kind}`;
    setTimeout(() => {
      if (el.alertBanner.textContent === msg) {
        el.alertBanner.className = "alert hidden";
      }
    }, 6500);
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function normMacLower(raw) {
    const cleaned = String(raw || "").trim().toLowerCase().replace(/-/g, ":");
    if (/^[0-9a-f]{12}$/.test(cleaned)) {
      return cleaned.match(/.{2}/g).join(":");
    }
    return cleaned;
  }

  async function apiFetch(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await resp.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { detail: text };
    }
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  function getAllCatalogItems() {
    const os = state.catalog?.os || {};
    return [
      ...(os.windows || []),
      ...(os.linux || []),
      ...(os.tools || []),
    ];
  }

  function getSelectedCatalogItem() {
    return getAllCatalogItems().find((x) => x.id === state.selectedOsId) || null;
  }

  function isBootItemSelected() {
    const item = getSelectedCatalogItem();
    return Boolean(item && (item.family === "linux" || item.family === "tools"));
  }

  function checkInfraForMac(macStr) {
    const target = normMacLower(macStr);
    const match = state.networkDevices.find((d) => normMacLower(d.mac) === target);
    const isInfra = Boolean(match && match.is_infrastructure);
    state.selectedDeviceIsInfra = isInfra;

    if (el.infraWarningBanner) {
      el.infraWarningBanner.classList.toggle("hidden", !isInfra);
    }
    if (el.deployModeRadio) {
      el.deployModeRadio.disabled = isInfra;
      if (isInfra && el.deployModeRadio.checked) {
        const testRadio = document.querySelector('input[name="deployMode"][value="winpe_test"]');
        if (testRadio) testRadio.checked = true;
      }
    }
    if (el.deployModeCard) {
      el.deployModeCard.classList.toggle("disabled-card", isInfra);
    }
    return isInfra;
  }

  function renderNetworkDevices() {
    if (!el.networkDevicesList) return;
    const query = state.deviceSearch.trim().toLowerCase();
    const filtered = state.networkDevices.filter((dev) => {
      if (!query) return true;
      const hay = `${dev.hostname || ""} ${dev.ip || ""} ${dev.vendor || ""} ${dev.mac || ""} ${dev.source || ""} ${dev.label || ""}`.toLowerCase();
      return hay.includes(query);
    });

    if (el.networkDevicesCount) {
      el.networkDevicesCount.textContent = query
        ? `Zobrazených ${filtered.length} z ${state.networkDevices.length} zariadení`
        : `Nájdených ${state.networkDevices.length} zariadení v sieti`;
    }

    if (filtered.length === 0) {
      el.networkDevicesList.innerHTML = `<p class="muted">Žiadne zariadenie nezodpovedá filtru. Môžeš zadať MAC adresu ručne nižšie.</p>`;
      return;
    }

    el.networkDevicesList.innerHTML = "";
    const curNorm = normMacLower(state.selectedMac);

    filtered.forEach((dev) => {
      const card = document.createElement("button");
      card.type = "button";
      const devNorm = normMacLower(dev.mac);
      const isActive = curNorm && curNorm === devNorm;
      card.className = `net-device-card ${isActive ? "active" : ""} ${dev.is_infrastructure ? "infra" : ""}`;

      const dotCls = dev.online ? "dot-online" : "dot-offline";
      const srcBadge = dev.source === "pxe"
        ? `<span class="badge badge-pxe">PXE</span>`
        : dev.source === "arp"
          ? `<span class="badge badge-arp">ARP</span>`
          : `<span class="badge">História</span>`;
      const platBadge = dev.platform ? `<span class="badge">${escapeHtml(dev.platform.toUpperCase())}</span>` : "";
      const infraBadge = dev.is_infrastructure
        ? `<span class="badge badge-infra">[Infraštruktúra]</span>`
        : "";

      const title = dev.hostname || dev.ip || dev.mac;
      card.innerHTML = `
        <div class="net-dev-top">
          <span class="net-dev-title"><span class="net-dot ${dotCls}"></span>${escapeHtml(title)}</span>
          <span class="net-dev-badges">${infraBadge} ${srcBadge} ${platBadge}</span>
        </div>
        <div class="net-dev-meta">
          <span>${escapeHtml(dev.ip || "bez IP")}</span>
          <span>•</span>
          <span>${escapeHtml(dev.vendor || "Neznámy výrobca")}</span>
          <span>•</span>
          <span class="mono">${escapeHtml(dev.mac)}</span>
        </div>
      `;

      card.addEventListener("click", () => {
        state.selectedMac = devNorm;
        el.macInput.value = devNorm;
        el.selectedMacBadge.textContent = dev.is_infrastructure
          ? `Infraštruktúra: ${dev.mac} (${dev.ip || "LAN"})`
          : `Cieľ: ${dev.mac}${dev.hostname ? ` (${dev.hostname})` : ""}`;
        if (!dev.is_infrastructure && dev.hostname && !el.hostnameInput.value.trim()) {
          const asciiHost = dev.hostname.replace(/[^A-Za-z0-9-]/g, "").slice(0, 15);
          if (asciiHost) el.hostnameInput.value = asciiHost;
        }
        checkInfraForMac(devNorm);
        renderNetworkDevices();
        renderClients();
      });

      el.networkDevicesList.appendChild(card);
    });
  }

  function renderAccounts() {
    el.accountsContainer.innerHTML = "";
    state.accounts.forEach((acc, idx) => {
      const row = document.createElement("div");
      row.className = "account-row";
      row.innerHTML = `
        <input type="text" class="acc-user" maxlength="20" placeholder="Meno účtu" value="${escapeHtml(acc.username)}">
        <select class="acc-role">
          <option value="admin" ${acc.role === "admin" ? "selected" : ""}>Admin</option>
          <option value="standard" ${acc.role === "standard" ? "selected" : ""}>Bežný používateľ</option>
        </select>
        <input type="password" class="acc-pass" placeholder="Zadajte vlastné heslo (ponechať prázdne = bez hesla)" value="${escapeHtml(acc.password)}">
        <label class="checkbox-inline" title="Vynútiť zmenu hesla pri prvom prihlásení">
          <input type="checkbox" class="acc-chg" ${acc.require_password_change ? "checked" : ""}>
          <span>Zmeniť heslo</span>
        </label>
        <button type="button" class="btn btn-small btn-danger acc-del" ${state.accounts.length <= 1 ? "disabled" : ""}>X</button>
      `;

      row.querySelector(".acc-user").addEventListener("input", (e) => {
        state.accounts[idx].username = e.target.value;
      });
      row.querySelector(".acc-role").addEventListener("change", (e) => {
        state.accounts[idx].role = e.target.value;
      });
      row.querySelector(".acc-pass").addEventListener("input", (e) => {
        state.accounts[idx].password = e.target.value;
      });
      row.querySelector(".acc-chg").addEventListener("change", (e) => {
        state.accounts[idx].require_password_change = e.target.checked;
      });
      row.querySelector(".acc-del").addEventListener("click", () => {
        if (state.accounts.length > 1) {
          state.accounts.splice(idx, 1);
          renderAccounts();
        }
      });

      el.accountsContainer.appendChild(row);
    });
  }

  function updateTpmCheckboxForOs(osId) {
    const winItems = state.catalog?.os?.windows || [];
    const item = winItems.find((w) => w.id === osId);
    if (!item) return;
    el.tpmBypassInput.disabled = !item.supports_tpm_bypass;
    if (!item.supports_tpm_bypass) {
      el.tpmBypassInput.checked = false;
    }
  }

  function syncFormForSelectedCategory() {
    const item = getSelectedCatalogItem();
    const isBootItem = Boolean(item && (item.family === "linux" || item.family === "tools"));

    if (el.tpmBypassRow) el.tpmBypassRow.classList.toggle("hidden", isBootItem);
    if (el.windowsAccountsSection) el.windowsAccountsSection.classList.toggle("hidden", isBootItem);
    if (el.windowsAppsSection) el.windowsAppsSection.classList.toggle("hidden", isBootItem);
    if (el.windowsModeGrid) el.windowsModeGrid.classList.toggle("hidden", isBootItem);
    if (el.bootItemInfoBox) el.bootItemInfoBox.classList.toggle("hidden", !isBootItem);

    if (isBootItem) {
      el.autoBootInput.checked = true;
      el.submitJobBtn.textContent = "Nabootovať Live / Nástroj po sieti (1× PXE)";
    } else {
      updateTpmCheckboxForOs(state.selectedOsId);
      checkInfraForMac(state.selectedMac);
      el.submitJobBtn.textContent = "Uložiť úlohu do fronty";
    }
  }

  function renderOsCatalog() {
    if (!state.catalog) return;
    const os = state.catalog.os || {};
    const groups = [
      { key: "windows", title: "1. Windows (od najnovších)" },
      { key: "linux", title: "2. Linux (od najnovších — PXE Boot)" },
      { key: "tools", title: "3. IT Tools (servisné nástroje — PXE Boot)" },
    ];

    const allItems = getAllCatalogItems();
    const currentValid = allItems.some((x) => x.id === state.selectedOsId && x.available);
    if (!currentValid) {
      const firstAvail = allItems.find((x) => x.available);
      if (firstAvail) {
        state.selectedOsId = firstAvail.id;
      }
    }

    el.osCatalogContainer.innerHTML = "";

    groups.forEach((grp) => {
      const box = document.createElement("div");
      box.className = "os-group";
      const items = os[grp.key] || [];
      let html = `<div class="os-group-title">${escapeHtml(grp.title)}</div>`;
      items.forEach((item) => {
        const avail = Boolean(item.available);
        const checked = state.selectedOsId === item.id ? "checked" : "";
        const disabled = avail ? "" : "disabled";
        let tag = "";
        if (!avail) {
          tag = ` <span class="muted">(Nedostupné)</span>`;
        } else if (grp.key === "windows") {
          tag = ` <span class="badge badge-cache">Index ${escapeHtml(item.wim_index || 1)}</span>`;
        } else if (grp.key === "linux") {
          tag = ` <span class="badge badge-odt">Linux PXE</span>`;
        } else {
          tag = ` <span class="badge badge-vm">IT Tool</span>`;
        }
        const titleAttr = item.note ? `title="${escapeHtml(item.note)}"` : "";
        html += `
          <label class="os-item ${avail ? "" : "unavailable"}" ${titleAttr}>
            <input type="radio" name="osSelect" value="${escapeHtml(item.id)}" ${checked} ${disabled}>
            <span>${escapeHtml(item.name)}${tag}</span>
          </label>
        `;
      });
      box.innerHTML = html;
      box.querySelectorAll('input[name="osSelect"]').forEach((radio) => {
        radio.addEventListener("change", (e) => {
          state.selectedOsId = e.target.value;
          syncFormForSelectedCategory();
        });
      });
      el.osCatalogContainer.appendChild(box);
    });
    syncFormForSelectedCategory();
  }

  function renderPresetsAndApps() {
    if (!state.catalog) return;
    const presets = state.catalog.presets || [];
    const categories = state.catalog.categories || [];
    const apps = state.catalog.apps || [];

    el.presetsContainer.innerHTML = "";
    presets.forEach((preset) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-small btn-secondary";
      btn.textContent = preset.name;
      btn.title = preset.description || "";
      btn.addEventListener("click", () => {
        state.selectedApps = new Set(preset.apps || []);
        renderAppsCheckboxes(categories, apps);
      });
      el.presetsContainer.appendChild(btn);
    });

    renderAppsCheckboxes(categories, apps);
  }

  function appBadgeHtml(app) {
    const badges = [];
    if (app.install_source === "odt") {
      badges.push(`<span class="badge badge-odt">${app.cache_status === "odt_ready" ? "ODT Ready" : "ODT XML"}</span>`);
    } else if (app.cached) {
      badges.push(`<span class="badge badge-cache">Cache 1 Gbps</span>`);
    } else {
      badges.push(`<span class="badge badge-winget">WinGet</span>`);
    }
    if (app.vm_only) {
      badges.push(`<span class="badge badge-vm">VM</span>`);
    }
    return badges.join(" ");
  }

  function renderAppsCheckboxes(categories, apps) {
    el.appsContainer.innerHTML = "";
    const knownCatIds = new Set(categories.map((c) => c.id));
    const renderCategoryList = [...categories];
    if (apps.some((a) => !knownCatIds.has(a.category))) {
      renderCategoryList.push({ id: "__other__", name: "Ostatné" });
    }
    renderCategoryList.forEach((cat) => {
      const catApps = cat.id === "__other__"
        ? apps.filter((a) => !knownCatIds.has(a.category))
        : apps.filter((a) => a.category === cat.id);
      if (catApps.length === 0) return;
      const box = document.createElement("div");
      box.className = "app-cat-box";
      box.innerHTML = `<h4>${escapeHtml(cat.name)}</h4>`;
      catApps.forEach((app) => {
        const row = document.createElement("div");
        row.className = "app-item";
        const checked = state.selectedApps.has(app.id) ? "checked" : "";
        row.innerHTML = `
          <label>
            <input type="checkbox" value="${escapeHtml(app.id)}" ${checked}>
            <span>${escapeHtml(app.name)}</span>
          </label>
          <span>${appBadgeHtml(app)}</span>
        `;
        row.querySelector("input").addEventListener("change", (e) => {
          if (e.target.checked) {
            state.selectedApps.add(app.id);
          } else {
            state.selectedApps.delete(app.id);
          }
        });
        box.appendChild(row);
      });
      el.appsContainer.appendChild(box);
    });
  }

  function renderClients() {
    el.clientsCount.textContent = `${state.clients.length} klientov`;
    if (state.clients.length === 0) {
      el.clientsList.innerHTML = `<p class="muted">Zatiaľ žiadni zaradení klienti vo fronte.</p>`;
      return;
    }
    el.clientsList.innerHTML = "";
    const curNorm = normMacLower(state.selectedMac);
    state.clients.forEach((client) => {
      const card = document.createElement("div");
      const activeClass = curNorm === normMacLower(client.mac) ? "active" : "";
      card.className = `client-card ${activeClass}`;
      card.innerHTML = `
        <div class="client-top">
          <span class="client-mac">${escapeHtml(client.mac)}</span>
          <span class="badge badge-status-${escapeHtml(client.status)}">${escapeHtml(client.status)}</span>
        </div>
        <div class="client-meta">
          Host: <strong>${escapeHtml(client.hostname)}</strong> |
          IP: ${escapeHtml(client.last_ip || "n/a")} |
          FW: ${escapeHtml(client.platform || "auto")} |
          Režim: ${escapeHtml(client.mode)} |
          AutoBoot: ${client.auto_boot ? "ANO" : "NIE"}
        </div>
        <div class="client-actions">
          <button type="button" class="btn btn-small btn-secondary btn-load">Načítať</button>
          <button type="button" class="btn btn-small btn-secondary btn-cancel">Zrušiť job</button>
          <button type="button" class="btn btn-small btn-danger btn-del">Zmazať</button>
        </div>
      `;

      card.querySelector(".btn-load").addEventListener("click", () => loadClientIntoForm(client));
      card.querySelector(".btn-cancel").addEventListener("click", async () => {
        try {
          await apiFetch(`/api/jobs/${encodeURIComponent(client.mac)}/cancel`, { method: "POST" });
          showAlert(`Job pre ${client.mac} zrušený (heslá redaktované, auto_boot=false).`);
          await refreshOperationalData();
        } catch (err) {
          showAlert(`Chyba pri zrušení: ${err.message}`, "error");
        }
      });
      card.querySelector(".btn-del").addEventListener("click", async () => {
        try {
          await apiFetch(`/api/queue/${encodeURIComponent(client.mac)}`, { method: "DELETE" });
          showAlert(`Klient ${client.mac} zmazaný z fronty.`);
          await refreshOperationalData();
        } catch (err) {
          showAlert(`Chyba pri mazaní: ${err.message}`, "error");
        }
      });
      el.clientsList.appendChild(card);
    });
  }

  function loadClientIntoForm(client) {
    state.selectedMac = normMacLower(client.mac);
    el.macInput.value = state.selectedMac;
    el.selectedMacBadge.textContent = `Vybraný klient: ${client.mac}`;
    el.hostnameInput.value = client.hostname || "";
    el.notesInput.value = client.notes || "";
    el.autoBootInput.checked = Boolean(client.auto_boot);

    const jobCfg = client.job_config || {};
    const targetOsId = jobCfg.boot_item_id || jobCfg.os_id;
    if (targetOsId) {
      state.selectedOsId = targetOsId;
      renderOsCatalog();
    }
    el.tpmBypassInput.checked = Boolean(jobCfg.tpm_bypass);
    el.allowWingetInput.checked = Boolean(jobCfg.allow_online_winget);
    if (el.createToolboxShortcutInput) {
      el.createToolboxShortcutInput.checked = Boolean(jobCfg.create_toolbox_shortcut);
    }

    if (Array.isArray(jobCfg.selected_apps)) {
      state.selectedApps = new Set(jobCfg.selected_apps);
      if (state.catalog) {
        renderAppsCheckboxes(state.catalog.categories || [], state.catalog.apps || []);
      }
    }

    if (Array.isArray(jobCfg.accounts) && jobCfg.accounts.length > 0) {
      state.accounts = jobCfg.accounts.map((a) => ({
        username: a.username || "marel-admin",
        role: a.role || "admin",
        password: "",
        require_password_change: Boolean(a.require_password_change),
      }));
      renderAccounts();
    }

    const modeRadio = document.querySelector(`input[name="deployMode"][value="${client.mode}"]`);
    if (modeRadio) modeRadio.checked = true;
    checkInfraForMac(client.mac);
    syncFormForSelectedCategory();
    renderNetworkDevices();
    renderClients();
  }

  function renderEvents(events) {
    el.eventsCount.textContent = `${events.length} udalostí`;
    if (events.length === 0) {
      el.eventsList.innerHTML = `<p class="muted">Zatiaľ žiadne udalosti.</p>`;
      return;
    }
    el.eventsList.innerHTML = "";
    events.forEach((ev) => {
      const row = document.createElement("div");
      row.className = "event-row";
      row.innerHTML = `
        <span class="muted">${escapeHtml(ev.created_at)}</span>
        <span class="client-mac">${escapeHtml(ev.mac)}</span>
        <span class="badge badge-status-${escapeHtml(ev.state)}">${escapeHtml(ev.state)}</span>
        <span>${escapeHtml(ev.message || "")}</span>
      `;
      el.eventsList.appendChild(row);
    });
  }

  function formatWinpeTierLabel(winpe) {
    if (!winpe || winpe.tier === "missing") {
      return "Chýba (nahraj Windows ISO)";
    }
    if (winpe.tier === "base") {
      return "Base (Linux-native)";
    }
    return "Gold (DISM)";
  }

  async function refreshStaticAndHealth() {
    const [health, catalog] = await Promise.all([apiFetch("/health"), apiFetch("/api/catalog")]);
    state.catalog = catalog;
    const winpe = health.winpe_status || catalog.winpe || { tier: health.artifacts?.winpe_boot_wim ? "gold" : "missing" };
    const winpeLabel = formatWinpeTierLabel(winpe);
    el.healthDot.className = health.status === "ok" ? "brand-dot ok" : "brand-dot";
    el.healthSummary.textContent = `Server ${health.api_base_url || health.server_ip} | v${health.version} | WinPE: ${winpeLabel}`;
    if (el.winpeStatusPill) {
      el.winpeStatusPill.textContent = `WinPE: ${winpeLabel}`;
      el.winpeStatusPill.title = winpe.tier === "missing"
        ? "Nahraj Windows 10/11 ISO v karte Správa ISO pre automatické vytvorenie Base WinPE"
        : `Zdroj: ${winpe.source_iso || "lokálny obraz"} (${formatBytes(winpe.boot_wim_bytes || 0)})`;
    }
    if (el.winpeManageStatusText) {
      if (winpe.tier === "missing") {
        el.winpeManageStatusText.textContent = "Stav WinPE: CHÝBA boot.wim — nahraj a importuj prvé Windows 10/11 ISO nižšie a Base WinPE sa extrahuje automaticky na Linuxe.";
      } else if (winpe.tier === "base") {
        el.winpeManageStatusText.textContent = `Stav WinPE: Base (Linux-native, ${formatBytes(winpe.boot_wim_bytes || 0)}, zdroj: ${winpe.source_iso || "ISO"}) — pripravené na PXE boot (Hyper-V, VMware, štandardné PC).`;
      } else {
        el.winpeManageStatusText.textContent = `Stav WinPE: Gold (${formatBytes(winpe.boot_wim_bytes || 0)}) — kompletný zavádzač vrátane offline ovládačov.`;
      }
    }
    const cacheInfo = catalog.cache || {};
    el.cacheSummary.textContent = `Cache 1 Gbps: ${cacheInfo.cached_count || 0}/${cacheInfo.total_apps || 0} | ODT: ${(cacheInfo.odt || {}).status || "n/a"}`;
    const filesUrl = catalog.server?.files_url;
    if (el.toolboxShortcutUrlHint && filesUrl) {
      el.toolboxShortcutUrlHint.textContent = `${filesUrl}/toolbox/`;
    }
    if (el.toolboxDirLink && filesUrl) {
      el.toolboxDirLink.href = `${filesUrl}/toolbox/`;
      el.toolboxDirLink.textContent = `${filesUrl}/toolbox/`;
    }
    renderOsCatalog();
    renderPresetsAndApps();
  }

  async function refreshNetworkDevices(forceRefresh = false) {
    const qs = forceRefresh ? "?refresh=1" : "";
    const data = await apiFetch(`/api/network-devices${qs}`);
    state.networkDevices = data.devices || [];
    checkInfraForMac(state.selectedMac);
    renderNetworkDevices();
  }

  async function refreshOperationalData() {
    const [clientsData, eventsData, liveData] = await Promise.all([
      apiFetch("/api/clients"),
      apiFetch("/api/events?limit=25"),
      apiFetch("/api/live-bundles"),
    ]);
    state.clients = clientsData.clients || [];
    state.liveBundles = liveData.bundles || [];
    renderClients();
    renderEvents(eventsData.events || []);
    renderLiveBundles();
  }

  function liveStatusLabel(bundle) {
    if (bundle.is_expired && bundle.last_status === "pending") {
      return { cls: "expired", text: "Expirovaný" };
    }
    const map = {
      pending: { cls: "pending", text: "Čaká" },
      running: { cls: "running", text: "Inštaluje sa" },
      completed: { cls: "completed", text: "Dokončené" },
      failed: { cls: "failed", text: "Chyba" },
    };
    return map[bundle.last_status] || { cls: "pending", text: bundle.last_status || "Čaká" };
  }

  function renderActiveLiveBundle(bundle) {
    if (!bundle || !el.liveActiveBox) return;
    state.activeLiveBundle = bundle;
    el.liveActiveBox.classList.remove("hidden");
    el.livePinDisplay.textContent = bundle.pin;
    el.livePinExpiry.textContent = `Platí do: ${bundle.expires_at}`;
    el.liveRunCommandInput.value = bundle.run_command || "";
    el.downloadLiveCmdLink.href = bundle.cmd_download_url || `/r/${bundle.pin}/install.cmd`;
    el.downloadLiveCmdLink.setAttribute("download", `MAREL-Ninite-${bundle.pin}.cmd`);
  }

  function renderLiveBundles() {
    if (!el.liveBundlesList) return;
    if (!state.liveBundles || state.liveBundles.length === 0) {
      el.liveBundlesList.innerHTML = `<p class="muted">Zatiaľ neboli vytvorené žiadne Live / Ninite balíky.</p>`;
      return;
    }
    el.liveBundlesList.innerHTML = "";
    state.liveBundles.slice(0, 8).forEach((b) => {
      const st = liveStatusLabel(b);
      const row = document.createElement("div");
      row.className = `manage-row ${b.is_expired ? "disabled-row" : ""}`;
      const appsCount = (b.app_ids || []).length;
      const hostInfo = b.last_hostname ? ` • PC: ${escapeHtml(b.last_hostname)}` : "";
      const shortcutTag = b.create_toolbox_shortcut ? ` • +Servisný disk` : "";
      row.innerHTML = `
        <div class="manage-row-main">
          <div>
            <strong class="mono">PIN ${escapeHtml(b.pin)}</strong>
            <span class="badge badge-live-${escapeHtml(st.cls)}">${escapeHtml(st.text)}</span>
            ${b.label ? `<span class="badge">${escapeHtml(b.label)}</span>` : ""}
          </div>
          <div class="muted">${appsCount} aplikácií${shortcutTag}${hostInfo} • Spustení: ${b.used_count || 0} • Platí do: ${escapeHtml(b.expires_at)}</div>
        </div>
        <div class="manage-row-actions">
          <button type="button" class="btn btn-small btn-secondary btn-show-live">Zobraziť</button>
          <a class="btn btn-small btn-secondary" href="${escapeHtml(b.cmd_download_url)}" download="MAREL-Ninite-${escapeHtml(b.pin)}.cmd">.cmd</a>
        </div>
      `;
      row.querySelector(".btn-show-live").addEventListener("click", () => renderActiveLiveBundle(b));
      el.liveBundlesList.appendChild(row);
    });
  }

  async function submitJobPayload(payload) {
    try {
      const res = await apiFetch("/api/jobs", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      state.selectedMac = res.entry.mac;
      el.selectedMacBadge.textContent = `Vybraný klient: ${res.entry.mac}`;
      showAlert(`Úloha pre ${res.entry.mac} (${res.entry.mode}) bola uložená do fronty.`);
      await Promise.all([refreshOperationalData(), refreshNetworkDevices(false)]);
    } catch (err) {
      showAlert(`Uloženie zlyhalo: ${err.message}`, "error");
    }
  }

  el.addAccountBtn.addEventListener("click", () => {
    state.accounts.push({ username: "", role: "standard", password: "", require_password_change: false });
    renderAccounts();
  });

  el.newClientBtn.addEventListener("click", () => {
    state.selectedMac = "";
    el.macInput.value = "";
    el.macInput.focus();
    el.selectedMacBadge.textContent = "Nový klient (zadaj MAC)";
    checkInfraForMac("");
    renderNetworkDevices();
    renderClients();
  });

  el.macInput.addEventListener("input", () => {
    state.selectedMac = normMacLower(el.macInput.value);
    el.selectedMacBadge.textContent = state.selectedMac ? `Cieľ: ${state.selectedMac}` : "Vyber alebo zadaj MAC";
    checkInfraForMac(state.selectedMac);
    renderNetworkDevices();
    renderClients();
  });

  if (el.deviceSearchInput) {
    el.deviceSearchInput.addEventListener("input", () => {
      state.deviceSearch = el.deviceSearchInput.value;
      renderNetworkDevices();
    });
  }

  if (el.refreshNetworkBtn) {
    el.refreshNetworkBtn.addEventListener("click", async () => {
      try {
        await refreshNetworkDevices(true);
        showAlert("Zoznam zariadení v sieti bol obnovený.");
      } catch (err) {
        showAlert(`Skenovanie siete zlyhalo: ${err.message}`, "error");
      }
    });
  }

  el.refreshAllBtn.addEventListener("click", async () => {
    try {
      await Promise.all([refreshStaticAndHealth(), refreshOperationalData(), refreshNetworkDevices(true)]);
      if (state.activeTab === "manage") {
        await refreshManageData();
      }
      showAlert("Stav úspešne obnovený.");
    } catch (err) {
      showAlert(`Obnovenie zlyhalo: ${err.message}`, "error");
    }
  });

  // ------------------------------------------------------------------
  // Phase 4B: Tab 2 (Správa ISO & Katalógu)
  // ------------------------------------------------------------------

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n <= 0) return "0 B";
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    const idx = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
    return `${(n / (1024 ** idx)).toFixed(idx >= 2 ? 2 : 0)} ${units[idx]}`;
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    const isManage = tabName === "manage";
    el.tabDeployBtn.classList.toggle("active", !isManage);
    el.tabManageBtn.classList.toggle("active", isManage);
    el.deployTabPanel.classList.toggle("hidden", isManage);
    el.manageTabPanel.classList.toggle("hidden", !isManage);
    if (isManage) {
      refreshManageData().catch((err) => showAlert(`Načítanie správy zlyhalo: ${err.message}`, "error"));
    }
  }

  if (el.tabDeployBtn && el.tabManageBtn) {
    el.tabDeployBtn.addEventListener("click", () => switchTab("deploy"));
    el.tabManageBtn.addEventListener("click", () => switchTab("manage"));
  }

  async function refreshManageData() {
    const [adminCat, dropzone, rdCfg, tvCfg, toolbox] = await Promise.all([
      apiFetch("/api/catalog?include_disabled=1"),
      apiFetch("/api/iso/dropzone"),
      apiFetch("/api/catalog/rustdesk-config"),
      apiFetch("/api/catalog/teamviewer-host"),
      apiFetch("/api/toolbox"),
    ]);
    state.adminCatalog = adminCat;
    state.dropzone = dropzone;
    state.rustdeskConfig = rdCfg;
    state.teamviewerHost = tvCfg;
    state.toolbox = toolbox;
    renderDropzone();
    renderManageOs();
    renderManageAppsAndPresets();
    renderRustdeskStatus();
    renderTeamviewerHostStatus();
    renderToolbox();
  }

  function renderToolbox() {
    const tb = state.toolbox;
    if (!tb || !el.toolboxFilesList) return;
    if (el.toolboxDirLink && tb.toolbox_url) {
      el.toolboxDirLink.href = tb.toolbox_url;
      el.toolboxDirLink.textContent = tb.toolbox_url;
    }
    const files = tb.files || [];
    if (files.length === 0) {
      el.toolboxFilesList.innerHTML = `<p class="muted">Servisný disk je prázdny. Nahraj portable nástroje (.exe, .zip, .7z, ovládače, skripty) cez formulár vyššie.</p>`;
      return;
    }
    el.toolboxFilesList.innerHTML = "";
    files.forEach((f) => {
      const row = document.createElement("div");
      row.className = "manage-row";
      row.innerHTML = `
        <div class="manage-row-main">
          <a href="${escapeHtml(f.url)}" target="_blank" rel="noopener"><strong class="mono">${escapeHtml(f.name)}</strong></a>
          <div class="muted">${formatBytes(f.size_bytes)} • ${escapeHtml(f.modified_at || "")}</div>
        </div>
        <div class="manage-row-actions">
          <a class="btn btn-small btn-secondary" href="${escapeHtml(f.url)}" download>Stiahnuť</a>
          <button type="button" class="btn btn-small btn-danger btn-del-toolbox">Zmazať</button>
        </div>
      `;
      row.querySelector(".btn-del-toolbox").addEventListener("click", async () => {
        if (!confirm(`Zmazať '${f.name}' zo servisného disku?`)) return;
        try {
          await apiFetch(`/api/toolbox/${encodeURIComponent(f.name)}`, { method: "DELETE" });
          showAlert(`Súbor ${f.name} bol zmazaný zo servisného disku.`);
          await refreshManageData();
        } catch (err) {
          showAlert(`Chyba pri mazaní súboru: ${err.message}`, "error");
        }
      });
      el.toolboxFilesList.appendChild(row);
    });
  }

  if (el.uploadToolboxBtn) {
    el.uploadToolboxBtn.addEventListener("click", async () => {
      const f = el.toolboxFileInput?.files?.[0];
      if (!f) {
        showAlert("Vyber súbor na nahratie na servisný disk.", "error");
        return;
      }
      const fd = new FormData();
      fd.append("file", f);
      el.uploadToolboxBtn.disabled = true;
      try {
        const resp = await fetch("/api/toolbox/upload", { method: "POST", body: fd });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          showAlert(`Nahratie zlyhalo: ${data.detail || resp.status}`, "error");
          return;
        }
        el.toolboxFileInput.value = "";
        showAlert(`Súbor ${data.name} nahratý na MAREL Servisný disk.`);
        await refreshManageData();
      } finally {
        el.uploadToolboxBtn.disabled = false;
      }
    });
  }

  if (el.refreshToolboxBtn) {
    el.refreshToolboxBtn.addEventListener("click", () => {
      refreshManageData().catch((err) => showAlert(`Obnovenie zlyhalo: ${err.message}`, "error"));
    });
  }

  function renderDropzone() {
    const dz = state.dropzone;
    if (!dz || !el.dropzoneList) return;
    if (el.dropzoneDiskInfo) {
      el.dropzoneDiskInfo.textContent = `ZFS voľné: ${formatBytes(dz.disk_free_bytes)} / ${formatBytes(dz.disk_total_bytes)}`;
    }
    const files = dz.files || [];
    if (files.length === 0) {
      el.dropzoneList.innerHTML = `<p class="muted">Dropzone je prázdny. Nahraj .iso cez formulár vyššie alebo ho nakopíruj do <code>/srv/deploy/dropzone/</code>.</p>`;
      return;
    }
    el.dropzoneList.innerHTML = "";
    files.forEach((f) => {
      const row = document.createElement("div");
      row.className = "manage-row";
      row.innerHTML = `
        <div class="manage-row-main">
          <strong class="mono">${escapeHtml(f.filename)}</strong>
          <div class="muted">${formatBytes(f.size_bytes)} • ${escapeHtml(f.modified_at || "")}</div>
        </div>
        <div class="manage-row-actions">
          <button type="button" class="btn btn-small btn-primary btn-inspect">Analyzovať a importovať</button>
          <button type="button" class="btn btn-small btn-danger btn-del-iso">Zmazať</button>
        </div>
      `;
      row.querySelector(".btn-inspect").addEventListener("click", () => inspectAndOpenWizard(f.filename));
      row.querySelector(".btn-del-iso").addEventListener("click", async () => {
        if (!confirm(`Zmazať ${f.filename} z Dropzone?`)) return;
        try {
          await apiFetch(`/api/iso/dropzone/${encodeURIComponent(f.filename)}`, { method: "DELETE" });
          showAlert(`ISO ${f.filename} bolo zmazané z Dropzone.`);
          await refreshManageData();
        } catch (err) {
          showAlert(`Chyba pri mazaní ISO: ${err.message}`, "error");
        }
      });
      el.dropzoneList.appendChild(row);
    });
  }

  async function uploadIsoChunked() {
    const file = el.isoFileInput?.files?.[0];
    if (!file) {
      showAlert("Vyber .iso súbor na nahratie.", "error");
      return;
    }
    if (!file.name.toLowerCase().endsWith(".iso")) {
      showAlert("Súbor musí mať príponu .iso.", "error");
      return;
    }

    const CHUNK_SIZE = 16 * 1024 * 1024;
    const totalChunks = Math.max(1, Math.ceil(file.size / CHUNK_SIZE));
    el.uploadIsoBtn.disabled = true;
    el.isoUploadProgressWrap.classList.remove("hidden");
    el.isoUploadProgressBar.style.width = "0%";
    el.isoUploadProgressText.textContent = "Inicializujem nahrávanie...";

    try {
      const initRes = await apiFetch("/api/iso/upload/init", {
        method: "POST",
        body: JSON.stringify({
          filename: file.name,
          total_size: file.size,
          total_chunks: totalChunks,
        }),
      });
      const uploadId = initRes.upload_id;
      const startedAt = performance.now();
      let uploadedBytes = 0;

      for (let i = 0; i < totalChunks; i += 1) {
        const start = i * CHUNK_SIZE;
        const end = Math.min(file.size, start + CHUNK_SIZE);
        const slice = file.slice(start, end);
        const resp = await fetch(`/api/iso/upload/${encodeURIComponent(uploadId)}/chunk?index=${i}`, {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: slice,
        });
        if (!resp.ok) {
          const errText = await resp.text();
          throw new Error(errText || `Chunk ${i} zlyhal (HTTP ${resp.status})`);
        }
        uploadedBytes += slice.size;
        const pct = Math.round((uploadedBytes / file.size) * 100);
        const elapsedSec = Math.max(0.1, (performance.now() - startedAt) / 1000);
        const mbps = (uploadedBytes / (1024 * 1024) / elapsedSec).toFixed(1);
        el.isoUploadProgressBar.style.width = `${pct}%`;
        el.isoUploadProgressText.textContent = `${pct}% (${formatBytes(uploadedBytes)} / ${formatBytes(file.size)}) • ${mbps} MB/s • blok ${i + 1}/${totalChunks}`;
      }

      el.isoUploadProgressText.textContent = "Spájam bloky do Dropzone...";
      await apiFetch(`/api/iso/upload/${encodeURIComponent(uploadId)}/complete`, { method: "POST" });
      showAlert(`ISO ${file.name} bolo úspešne nahraté do Dropzone.`);
      el.isoFileInput.value = "";
      await refreshManageData();
    } catch (err) {
      showAlert(`Nahrávanie ISO zlyhalo: ${err.message}`, "error");
    } finally {
      el.uploadIsoBtn.disabled = false;
    }
  }

  if (el.uploadIsoBtn) {
    el.uploadIsoBtn.addEventListener("click", uploadIsoChunked);
  }
  if (el.refreshDropzoneBtn) {
    el.refreshDropzoneBtn.addEventListener("click", () => refreshManageData());
  }
  if (el.closeWizardBtn) {
    el.closeWizardBtn.addEventListener("click", () => el.isoWizardBox.classList.add("hidden"));
  }

  async function inspectAndOpenWizard(filename) {
    el.isoWizardBox.classList.remove("hidden");
    el.isoWizardTitle.textContent = `Analýza ISO: ${filename}`;
    el.isoWizardBody.innerHTML = `<p class="muted">Prebieha analýza obsahu ISO cez 7z / wimlib-imagex (môže trvať niekoľko sekúnd)...</p>`;
    try {
      const info = await apiFetch("/api/iso/inspect", {
        method: "POST",
        body: JSON.stringify({ filename }),
      });
      renderIsoWizard(info);
    } catch (err) {
      el.isoWizardBody.innerHTML = `<p class="warning-text">Analýza zlyhala: ${escapeHtml(err.message)}</p>`;
    }
  }

  function renderIsoWizard(info) {
    if (info.detected_type === "windows_iso") {
      const eds = info.editions || [];
      let edRows = "";
      eds.forEach((ed, idx) => {
        edRows += `
          <div class="wizard-edition-row">
            <label class="checkbox-inline">
              <input type="checkbox" class="wiz-ed-check" data-idx="${idx}" checked>
              <span>Index ${escapeHtml(ed.index)}</span>
            </label>
            <input type="text" class="wiz-ed-name" data-idx="${idx}" value="${escapeHtml(ed.suggested_name)}">
            <input type="text" class="wiz-ed-slug" data-idx="${idx}" value="${escapeHtml(ed.suggested_slug)}">
          </div>
        `;
      });
      el.isoWizardBody.innerHTML = `
        <p>Detegovaný typ: <strong>Windows ISO (${escapeHtml((info.format || "wim").toUpperCase())})</strong> • ${eds.length} edícií</p>
        <div class="form-row">
          <label>Cieľový priečinok (group_slug pod /srv/deploy/wim/)</label>
          <input type="text" id="wizGroupSlug" value="${escapeHtml(info.suggested_group_slug)}">
        </div>
        <div style="margin:10px 0;">${edRows}</div>
        <label class="checkbox-row" style="margin-bottom:10px;">
          <input type="checkbox" id="wizDeleteSourceIso" checked>
          <span>Po importe automaticky zmazať zdrojové <code>.iso</code> (odporúčané — ušetrí miesto na ZFS)</span>
        </label>
        <button type="button" class="btn btn-primary" id="wizStartImportBtn">Spustiť extrakciu a import do katalógu</button>
      `;
      document.getElementById("wizStartImportBtn").addEventListener("click", async () => {
        const selectedEds = [];
        eds.forEach((ed, idx) => {
          const chk = el.isoWizardBody.querySelector(`.wiz-ed-check[data-idx="${idx}"]`);
          if (chk && chk.checked) {
            selectedEds.push({
              wim_index: ed.index,
              name: el.isoWizardBody.querySelector(`.wiz-ed-name[data-idx="${idx}"]`).value.trim(),
              id: el.isoWizardBody.querySelector(`.wiz-ed-slug[data-idx="${idx}"]`).value.trim(),
              profile_id: ed.profile_id,
              supports_tpm_bypass: ed.supports_tpm_bypass,
            });
          }
        });
        if (selectedEds.length === 0) {
          showAlert("Zaškrtni aspoň jednu edíciu Windows.", "error");
          return;
        }
        await startIsoImport({
          filename: info.filename,
          group_slug: document.getElementById("wizGroupSlug").value.trim(),
          editions: selectedEds,
          delete_source_iso: document.getElementById("wizDeleteSourceIso").checked,
        });
      });
      return;
    }

    el.isoWizardBody.innerHTML = `
      <p>Detegovaný typ: <strong>${escapeHtml(info.boot_type)}</strong></p>
      <div class="form-grid-2">
        <div class="form-row">
          <label>Kategória</label>
          <select id="wizLtCat">
            <option value="linux" ${info.category === "linux" ? "selected" : ""}>Linux (2. kategória)</option>
            <option value="tools" ${info.category === "tools" ? "selected" : ""}>IT Tools (3. kategória)</option>
          </select>
        </div>
        <div class="form-row">
          <label>Slug ID</label>
          <input type="text" id="wizLtSlug" value="${escapeHtml(info.suggested_slug)}">
        </div>
      </div>
      <div class="form-row">
        <label>Názov v menu</label>
        <input type="text" id="wizLtName" value="${escapeHtml(info.suggested_name)}">
      </div>
      <div class="form-row">
        <label>Boot parametre (cmdline)</label>
        <input type="text" id="wizLtCmdline" value="${escapeHtml(info.cmdline || "")}">
      </div>
      <label class="checkbox-row" style="margin-bottom:10px;">
        <input type="checkbox" id="wizDeleteSourceIso" checked>
        <span>Po importe automaticky zmazať zdrojové <code>.iso</code> (odporúčané)</span>
      </label>
      <button type="button" class="btn btn-primary" id="wizStartImportBtn">Spustiť extrakciu a import do katalógu</button>
    `;
    document.getElementById("wizStartImportBtn").addEventListener("click", async () => {
      await startIsoImport({
        filename: info.filename,
        category: document.getElementById("wizLtCat").value,
        slug: document.getElementById("wizLtSlug").value.trim(),
        name: document.getElementById("wizLtName").value.trim(),
        cmdline: document.getElementById("wizLtCmdline").value.trim(),
        delete_source_iso: document.getElementById("wizDeleteSourceIso").checked,
      });
    });
  }

  async function startIsoImport(payload) {
    try {
      const res = await apiFetch("/api/iso/import", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      el.isoWizardBox.classList.add("hidden");
      el.isoTaskStatusBox.classList.remove("hidden");
      el.isoTaskBar.style.width = "10%";
      el.isoTaskMsg.textContent = res.task?.message || "Import spustený...";
      pollIsoTask(res.task_id);
    } catch (err) {
      showAlert(`Spustenie importu zlyhalo: ${err.message}`, "error");
    }
  }

  function pollIsoTask(taskId) {
    const timer = setInterval(async () => {
      try {
        const task = await apiFetch(`/api/iso/tasks/${encodeURIComponent(taskId)}`);
        el.isoTaskBar.style.width = `${task.percent || 0}%`;
        el.isoTaskMsg.textContent = `${task.percent || 0}% — ${task.message || ""}`;
        if (task.status === "done" || task.status === "error") {
          clearInterval(timer);
          if (task.status === "done") {
            showAlert(task.message || "Import ISO dokončený.");
            await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
          } else {
            showAlert(task.message || "Import ISO zlyhal.", "error");
          }
        }
      } catch {
        clearInterval(timer);
      }
    }, 1500);
  }

  function renderManageOs() {
    if (!state.adminCatalog || !el.manageOsContainer) return;
    const os = state.adminCatalog.os || {};
    const groups = [
      { key: "windows", title: "1. Windows" },
      { key: "linux", title: "2. Linux" },
      { key: "tools", title: "3. IT Tools" },
    ];
    el.manageOsContainer.innerHTML = "";
    groups.forEach((grp) => {
      const items = os[grp.key] || [];
      const wrap = document.createElement("div");
      wrap.innerHTML = `<h3 style="margin:0 0 8px;">${escapeHtml(grp.title)} (${items.length})</h3>`;
      const list = document.createElement("div");
      list.className = "manage-list";
      items.forEach((item, idx) => {
        const row = document.createElement("div");
        row.className = `manage-row ${item.enabled ? "" : "disabled-row"}`;
        const metaTxt = grp.key === "windows"
          ? `${item.wim_path || "—"} (Index ${item.wim_index || 1})`
          : `${item.boot_type || ""} • ${item.kernel || item.efi || item.wim || "—"}`;
        row.innerHTML = `
          <div class="manage-row-main">
            <div>
              <strong>${escapeHtml(item.name)}</strong>
              <span class="badge">${escapeHtml(item.id)}</span>
              ${item.available ? `<span class="badge badge-cache">Dostupné</span>` : `<span class="badge badge-winget">Chýbajú dáta</span>`}
              ${item.enabled ? "" : `<span class="badge badge-status-cancelled">Skryté</span>`}
            </div>
            <div class="muted">${escapeHtml(metaTxt)} ${item.notes ? `• ${escapeHtml(item.notes)}` : ""}</div>
          </div>
          <div class="manage-row-actions">
            <button type="button" class="btn btn-small btn-secondary btn-up" ${idx === 0 ? "disabled" : ""}>↑</button>
            <button type="button" class="btn btn-small btn-secondary btn-down" ${idx === items.length - 1 ? "disabled" : ""}>↓</button>
            <button type="button" class="btn btn-small btn-secondary btn-edit-os">Upraviť</button>
            <button type="button" class="btn btn-small btn-secondary btn-toggle-os">${item.enabled ? "Skryť" : "Zobraziť"}</button>
            <button type="button" class="btn btn-small btn-danger btn-del-os">Odstrániť</button>
          </div>
        `;
        row.querySelector(".btn-up").addEventListener("click", () => swapOsOrder(items, idx, idx - 1));
        row.querySelector(".btn-down").addEventListener("click", () => swapOsOrder(items, idx, idx + 1));
        row.querySelector(".btn-toggle-os").addEventListener("click", async () => {
          await apiFetch(`/api/catalog/os/${encodeURIComponent(item.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !item.enabled }),
          });
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        row.querySelector(".btn-edit-os").addEventListener("click", async () => {
          const newName = prompt("Názov položky:", item.name);
          if (newName === null) return;
          const newNote = prompt("Poznámka:", item.notes || "");
          if (newNote === null) return;
          const patch = { name: newName.trim(), notes: newNote.trim() };
          if (grp.key === "windows") {
            const idxStr = prompt("WIM Index:", String(item.wim_index || 1));
            if (idxStr !== null && Number(idxStr) >= 1) patch.wim_index = Number(idxStr);
          } else {
            const argsStr = prompt("Boot parametre (boot_args):", item.boot_args || "");
            if (argsStr !== null) patch.boot_args = argsStr;
          }
          await apiFetch(`/api/catalog/os/${encodeURIComponent(item.id)}`, {
            method: "PATCH",
            body: JSON.stringify(patch),
          });
          showAlert(`Položka ${item.id} aktualizovaná.`);
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        row.querySelector(".btn-del-os").addEventListener("click", async () => {
          if (!confirm(`Odstrániť '${item.name}' z katalógu?`)) return;
          const delFiles = confirm("Zmazať aj súbory zo ZFS (ak ich nevyužíva iná edícia/položka)?\nOK = Zmazať aj súbory, Zrušiť = Len z katalógu");
          const res = await apiFetch(`/api/catalog/os/${encodeURIComponent(item.id)}?delete_files=${delFiles ? "true" : "false"}`, {
            method: "DELETE",
          });
          const skippedMsg = (res.skipped_shared_files || []).length > 0
            ? ` (zdieľaný súbor ponechaný: ${res.skipped_shared_files.join(", ")})`
            : "";
          showAlert(`Odstránené ${item.id}${skippedMsg}.`);
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        list.appendChild(row);
      });
      wrap.appendChild(list);
      el.manageOsContainer.appendChild(wrap);
    });
  }

  async function swapOsOrder(items, idxA, idxB) {
    const reordered = items.slice();
    const tmp = reordered[idxA];
    reordered[idxA] = reordered[idxB];
    reordered[idxB] = tmp;
    await apiFetch("/api/catalog/os/reorder", {
      method: "POST",
      body: JSON.stringify({ ids: reordered.map((x) => x.id) }),
    });
    await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
  }

  function renderRustdeskStatus() {
    const rd = state.rustdeskConfig;
    if (!rd || !el.rustdeskStatusText) return;
    if (rd.exists) {
      el.rustdeskStatusText.textContent = `Aktívny: rustdesk-config.toml (${formatBytes(rd.size_bytes)}, SHA-256: ${rd.sha256.slice(0, 12)}...)`;
    } else {
      el.rustdeskStatusText.textContent = "Nenahratý (použije sa predvolený RustDesk bez vlastného relay servera).";
    }
  }

  if (el.uploadRustdeskBtn) {
    el.uploadRustdeskBtn.addEventListener("click", async () => {
      const f = el.rustdeskFileInput?.files?.[0];
      if (!f) {
        showAlert("Vyber súbor rustdesk-config.toml.", "error");
        return;
      }
      const fd = new FormData();
      fd.append("file", f);
      const resp = await fetch("/api/catalog/rustdesk-config", { method: "POST", body: fd });
      if (!resp.ok) {
        showAlert("Nahratie RustDesk konfigurácie zlyhalo.", "error");
        return;
      }
      el.rustdeskFileInput.value = "";
      showAlert("rustdesk-config.toml bol uložený.");
      await refreshManageData();
    });
  }

  if (el.deleteRustdeskBtn) {
    el.deleteRustdeskBtn.addEventListener("click", async () => {
      await apiFetch("/api/catalog/rustdesk-config", { method: "DELETE" });
      showAlert("rustdesk-config.toml odstránený.");
      await refreshManageData();
    });
  }

  function renderTeamviewerHostStatus() {
    const tv = state.teamviewerHost;
    if (!tv || !el.tvHostStatusText) return;
    if (el.tvAliasTemplateInput && tv.device_alias_template) {
      el.tvAliasTemplateInput.value = tv.device_alias_template;
    }
    const idPart = tv.configured
      ? `CUSTOMCONFIGID: ${tv.custom_config_id_masked} • ASSIGNMENTID: ${tv.assignment_id_masked}`
      : "ID nenastavené";
    const msiPart = tv.msi_present
      ? `MSI: ${tv.msi_filename} (${formatBytes(tv.msi_size_bytes)}, SHA-256: ${String(tv.msi_sha256 || "").slice(0, 12)}...)`
      : "MSI chýba (nahraj TeamViewer_Host.msi)";
    el.tvHostStatusText.textContent = `${tv.configured && tv.msi_present ? "Pripravené" : "Čiastočné / nenastavené"}: ${idPart} • ${msiPart}`;
  }

  if (el.tvHostForm) {
    el.tvHostForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData();
      fd.append("custom_config_id", el.tvCustomConfigIdInput.value.trim());
      fd.append("assignment_id", el.tvAssignmentIdInput.value.trim());
      fd.append("device_alias_template", el.tvAliasTemplateInput.value.trim() || "%COMPUTERNAME%");
      const f = el.tvMsiFileInput?.files?.[0];
      if (f) {
        fd.append("file", f);
      }
      const resp = await fetch("/api/catalog/teamviewer-host", { method: "POST", body: fd });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showAlert(`Uloženie TeamViewer Host zlyhalo: ${data.detail || resp.status}`, "error");
        return;
      }
      el.tvCustomConfigIdInput.value = "";
      el.tvAssignmentIdInput.value = "";
      el.tvMsiFileInput.value = "";
      showAlert("Konfigurácia TeamViewer Host bola bezpečne uložená.");
      await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
    });
  }

  if (el.deleteTvHostBtn) {
    el.deleteTvHostBtn.addEventListener("click", async () => {
      if (!confirm("Odstrániť konfiguráciu plateného TeamViewer Host?")) return;
      const delMsi = confirm("Zmazať aj súbor TeamViewer_Host.msi z lokálnej cache?\nOK = Zmazať aj MSI, Zrušiť = Ponechať MSI");
      await apiFetch(`/api/catalog/teamviewer-host?delete_msi=${delMsi ? "true" : "false"}`, { method: "DELETE" });
      showAlert("Konfigurácia TeamViewer Host bola odstránená.");
      await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
    });
  }

  function renderManageAppsAndPresets() {
    if (!state.adminCatalog) return;
    const apps = state.adminCatalog.apps || [];
    const presets = state.adminCatalog.presets || [];
    if (el.manageAppsCount) el.manageAppsCount.textContent = `${apps.length} aplikácií`;

    // Preset apps checkboxes
    if (el.presetAppsPicker) {
      const checkedSet = new Set(
        Array.from(el.presetAppsPicker.querySelectorAll("input:checked")).map((i) => i.value)
      );
      el.presetAppsPicker.innerHTML = "";
      apps.forEach((a) => {
        const lbl = document.createElement("label");
        lbl.innerHTML = `<input type="checkbox" value="${escapeHtml(a.id)}" ${checkedSet.has(a.id) ? "checked" : ""}><span>${escapeHtml(a.name)}</span>`;
        el.presetAppsPicker.appendChild(lbl);
      });
    }

    // Presets list
    if (el.managePresetsList) {
      el.managePresetsList.innerHTML = "";
      presets.forEach((p) => {
        const row = document.createElement("div");
        row.className = "manage-row";
        row.innerHTML = `
          <div class="manage-row-main">
            <strong>${escapeHtml(p.name)}</strong> <span class="badge">${escapeHtml(p.id)}</span>
            <div class="muted">${(p.apps || []).length} aplikácií • ${escapeHtml(p.description || "")}</div>
          </div>
          <div class="manage-row-actions">
            <button type="button" class="btn btn-small btn-secondary btn-edit-preset">Upraviť</button>
            <button type="button" class="btn btn-small btn-danger btn-del-preset">Zmazať</button>
          </div>
        `;
        row.querySelector(".btn-edit-preset").addEventListener("click", () => {
          state.presetEditId = p.id;
          el.presetIdInput.value = p.id;
          el.presetIdInput.disabled = true;
          el.presetNameInput.value = p.name;
          el.presetDescInput.value = p.description || "";
          const set = new Set(p.apps || []);
          el.presetAppsPicker.querySelectorAll("input[type='checkbox']").forEach((cb) => {
            cb.checked = set.has(cb.value);
          });
        });
        row.querySelector(".btn-del-preset").addEventListener("click", async () => {
          if (!confirm(`Zmazať preset '${p.name}'?`)) return;
          await apiFetch(`/api/catalog/presets/${encodeURIComponent(p.id)}`, { method: "DELETE" });
          showAlert(`Preset ${p.id} zmazaný.`);
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        el.managePresetsList.appendChild(row);
      });
    }

    // Apps list
    if (el.manageAppsList) {
      el.manageAppsList.innerHTML = "";
      apps.forEach((a) => {
        const row = document.createElement("div");
        row.className = `manage-row ${a.enabled ? "" : "disabled-row"}`;
        row.innerHTML = `
          <div class="manage-row-main">
            <strong>${escapeHtml(a.name)}</strong> <span class="badge">${escapeHtml(a.id)}</span> ${appBadgeHtml(a)}
            <div class="muted">Kategória: ${escapeHtml(a.category)} • Súbor: ${escapeHtml(a.filename || "—")} • Args: <code>${escapeHtml(a.silent_args || "—")}</code></div>
          </div>
          <div class="manage-row-actions">
            <button type="button" class="btn btn-small btn-secondary btn-toggle-app">${a.enabled ? "Skryť" : "Zobraziť"}</button>
            <button type="button" class="btn btn-small btn-danger btn-del-app">Odstrániť</button>
          </div>
        `;
        row.querySelector(".btn-toggle-app").addEventListener("click", async () => {
          await apiFetch(`/api/catalog/apps/${encodeURIComponent(a.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !a.enabled }),
          });
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        row.querySelector(".btn-del-app").addEventListener("click", async () => {
          if (!confirm(`Odstrániť aplikáciu '${a.name}'?`)) return;
          const delFile = a.filename ? confirm(`Zmazať aj súbor '${a.filename}' z /srv/deploy/cache/apps/?`) : false;
          await apiFetch(`/api/catalog/apps/${encodeURIComponent(a.id)}?delete_file=${delFile ? "true" : "false"}`, {
            method: "DELETE",
          });
          showAlert(`Aplikácia ${a.id} odstránená.`);
          await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
        });
        el.manageAppsList.appendChild(row);
      });
    }
  }

  if (el.addAppForm) {
    el.addAppForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData();
      fd.append("name", el.newAppName.value.trim());
      fd.append("id", el.newAppId.value.trim());
      fd.append("category", el.newAppCat.value);
      fd.append("silent_args", el.newAppSilentArgs.value.trim());
      fd.append("winget_id", el.newAppWingetId.value.trim());
      const f = el.newAppFile?.files?.[0];
      if (f) {
        fd.append("file", f);
      } else {
        fd.append("install_source", "winget");
      }
      const resp = await fetch("/api/catalog/apps", { method: "POST", body: fd });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showAlert(`Pridanie aplikácie zlyhalo: ${data.detail || resp.status}`, "error");
        return;
      }
      el.addAppForm.reset();
      showAlert(`Aplikácia ${data.app?.name || ""} pridaná do katalógu.`);
      await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
    });
  }

  if (el.resetPresetFormBtn) {
    el.resetPresetFormBtn.addEventListener("click", () => {
      state.presetEditId = "";
      el.presetForm.reset();
      el.presetIdInput.disabled = false;
      el.presetAppsPicker.querySelectorAll("input[type='checkbox']").forEach((cb) => {
        cb.checked = false;
      });
    });
  }

  if (el.presetForm) {
    el.presetForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const appIds = Array.from(el.presetAppsPicker.querySelectorAll("input:checked")).map((cb) => cb.value);
      try {
        if (state.presetEditId) {
          await apiFetch(`/api/catalog/presets/${encodeURIComponent(state.presetEditId)}`, {
            method: "PATCH",
            body: JSON.stringify({
              name: el.presetNameInput.value.trim(),
              description: el.presetDescInput.value.trim(),
              apps: appIds,
            }),
          });
          showAlert(`Preset ${state.presetEditId} aktualizovaný.`);
        } else {
          await apiFetch("/api/catalog/presets", {
            method: "POST",
            body: JSON.stringify({
              id: el.presetIdInput.value.trim(),
              name: el.presetNameInput.value.trim(),
              description: el.presetDescInput.value.trim(),
              apps: appIds,
            }),
          });
          showAlert("Nový preset vytvorený.");
        }
        state.presetEditId = "";
        el.presetForm.reset();
        el.presetIdInput.disabled = false;
        await Promise.all([refreshStaticAndHealth(), refreshManageData()]);
      } catch (err) {
        showAlert(`Uloženie presetu zlyhalo: ${err.message}`, "error");
      }
    });
  }

  el.jobForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const mac = el.macInput.value.trim();
    if (!mac) {
      showAlert("Vyber zariadenie alebo zadaj MAC adresu cieľového počítača.", "error");
      el.macInput.focus();
      return;
    }

    const selectedItem = getSelectedCatalogItem();
    if (!selectedItem || !selectedItem.available) {
      showAlert("Vyber dostupný operačný systém alebo nástroj.", "error");
      return;
    }

    if (selectedItem.family === "linux" || selectedItem.family === "tools") {
      const payload = {
        mac,
        os_id: selectedItem.id,
        boot_item_id: selectedItem.id,
        mode: "boot_item",
        auto_boot: true,
        notes: el.notesInput.value.trim(),
      };
      await submitJobPayload(payload);
      return;
    }

    const mode = document.querySelector('input[name="deployMode"]:checked')?.value || "winpe_test";
    if (checkInfraForMac(mac) && mode === "deploy") {
      showAlert("Infraštruktúrne zariadenie (brána / deploy server) je chránené proti deštruktívnemu mode=deploy!", "error");
      return;
    }

    for (const acc of state.accounts) {
      if (!acc.username.trim()) {
        showAlert("Vyplň meno pre všetky používateľské účty.", "error");
        return;
      }
    }
    if (!state.accounts.some((a) => a.role === "admin")) {
      showAlert("Aspoň jeden účet musí mať rolu Admin.", "error");
      return;
    }

    const payload = {
      mac,
      os_id: state.selectedOsId,
      tpm_bypass: el.tpmBypassInput.checked,
      hostname: el.hostnameInput.value.trim(),
      accounts: state.accounts.map((a) => ({
        username: a.username.trim(),
        role: a.role,
        password: a.password,
        require_password_change: Boolean(a.require_password_change),
      })),
      selected_apps: Array.from(state.selectedApps),
      allow_online_winget: el.allowWingetInput.checked,
      create_toolbox_shortcut: Boolean(el.createToolboxShortcutInput?.checked),
      mode,
      auto_boot: el.autoBootInput.checked,
      notes: el.notesInput.value.trim(),
    };

    if (mode === "deploy") {
      state.pendingSubmitPayload = payload;
      el.confirmText.textContent = `Cieľová MAC: ${mac} | OS: ${payload.os_id} | Aplikácií: ${payload.selected_apps.length} | Účtov: ${payload.accounts.length}`;
      el.confirmDialog.showModal();
      return;
    }
    await submitJobPayload(payload);
  });

  if (el.createLiveBundleBtn) {
    el.createLiveBundleBtn.addEventListener("click", async () => {
      const appIds = Array.from(state.selectedApps);
      if (appIds.length === 0) {
        showAlert("Vyber aspoň jednu aplikáciu alebo preset pre Ninite režim.", "error");
        return;
      }
      el.createLiveBundleBtn.disabled = true;
      try {
        const res = await apiFetch("/api/live-bundles", {
          method: "POST",
          body: JSON.stringify({
            app_ids: appIds,
            create_toolbox_shortcut: Boolean(el.createToolboxShortcutInput?.checked),
            label: (el.notesInput.value || el.hostnameInput.value || "").trim(),
          }),
        });
        renderActiveLiveBundle(res);
        showAlert(`Live / Ninite balík pripravený (PIN ${res.pin}).`);
        await refreshOperationalData();
      } catch (err) {
        showAlert(`Vytvorenie Live balíka zlyhalo: ${err.message}`, "error");
      } finally {
        el.createLiveBundleBtn.disabled = false;
      }
    });
  }

  if (el.copyLiveCmdBtn) {
    el.copyLiveCmdBtn.addEventListener("click", async () => {
      const cmd = el.liveRunCommandInput?.value || "";
      if (!cmd) return;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(cmd);
        } else {
          el.liveRunCommandInput.select();
          document.execCommand("copy");
        }
        showAlert("Príkaz pre Win + R skopírovaný do schránky.");
      } catch {
        el.liveRunCommandInput.select();
        document.execCommand("copy");
        showAlert("Príkaz označený na skopírovanie.");
      }
    });
  }

  el.cancelConfirmBtn.addEventListener("click", () => {
    state.pendingSubmitPayload = null;
    el.confirmDialog.close();
  });

  el.proceedConfirmBtn.addEventListener("click", async () => {
    const payload = state.pendingSubmitPayload;
    state.pendingSubmitPayload = null;
    el.confirmDialog.close();
    if (payload) {
      await submitJobPayload(payload);
    }
  });

  async function init() {
    renderAccounts();
    try {
      await Promise.all([refreshStaticAndHealth(), refreshOperationalData(), refreshNetworkDevices(false)]);
    } catch (err) {
      showAlert(`Inicializácia zlyhala: ${err.message}`, "error");
    }
    setInterval(() => {
      refreshOperationalData().catch(() => {});
    }, 15000);
  }

  init();
})();
