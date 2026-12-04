'use strict';

const switchImportPanel = (() => {
  const form = document.getElementById('switch-import-form');
  const fileInput = document.getElementById('switch-import-file');
  const status = document.getElementById('switch-import-status');
  const result = document.getElementById('switch-import-result');
  const vlanList = document.getElementById('switch-import-vlans');
  const rows = document.getElementById('switch-import-ports');
  const maxFileBytes = 1024 * 1024;
  const maxPorts = 1024;
  const maxVlan = 4094;
  let request = 0;

  class InvalidConfig extends Error {}

  function vlanNumber(value) {
    if (!/^\d{1,4}$/.test(value) || Number(value) < 1 || Number(value) > maxVlan) {
      throw new InvalidConfig('VLAN numaraları 1–4094 aralığında olmalı.');
    }
    return Number(value);
  }

  function setVlanRanges(set, list, enabled) {
    for (const item of list.split(',')) {
      const parts = item.trim().split('-');
      const first = vlanNumber(parts[0]);
      const last = parts.length === 1 ? first : vlanNumber(parts[1]);
      if (parts.length > 2 || last < first) {
        throw new InvalidConfig('Dosyada geçersiz bir VLAN aralığı var.');
      }
      set.fill(enabled, first, last + 1);
    }
  }

  function formatVlans(set) {
    const ranges = [];
    for (let first = 1; first <= maxVlan; first++) {
      if (!set[first]) continue;
      let last = first;
      while (set[last + 1]) last++;
      ranges.push(last === first ? String(first) : first + '–' + last);
      first = last;
    }
    return ranges.join(', ');
  }

  function trunkVlans(port, value) {
    const [, action, list] = /^(?:(add|remove|except) )?(.+)$/.exec(value);
    const allowed = port.allowed ?? new Uint8Array(maxVlan + 1).fill(1, 1);
    if (!action || action === 'except') allowed.fill(+(action === 'except'), 1);
    if (!action && (list === 'all' || list === 'none')) {
      allowed.fill(+(list === 'all'), 1);
    } else {
      setVlanRanges(allowed, list, action === 'remove' || action === 'except' ? 0 : 1);
    }
    port.allowed = allowed;
  }

  function newPort(name) {
    return {name, layer2: false, mode: null, access: null, native: null, allowed: null,
      control: null, dot1x: false, mab: false};
  }

  function readPortCommand(port, line) {
    if (line === 'no switchport') {
      Object.assign(port, newPort(port.name));
      return;
    }
    const vlan = /^switchport (access|trunk native) vlan (.+)$/.exec(line);
    const mode = /^switchport mode (access|trunk|dynamic (?:auto|desirable))$/.exec(line);
    const allowed = /^switchport trunk allowed vlan (.+)$/.exec(line);
    const control = /^(?:authentication|access-session) port-control (auto|force-authorized|force-unauthorized)$/.exec(line);

    if (vlan) port[vlan[1] === 'access' ? 'access' : 'native'] = vlanNumber(vlan[2]);
    else if (mode) port.mode = mode[1];
    else if (allowed) trunkVlans(port, allowed[1]);
    else if (control) port.control = control[1];
    else if (line === 'dot1x pae authenticator') port.dot1x = true;
    else if (line === 'mab') port.mab = true;
    else if (line !== 'switchport') return;
    port.layer2 = true;
  }

  function parseConfig(text) {
    if (/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(text)) {
      throw new InvalidConfig('Dosya düz metin Cisco yapılandırma çıktısı olmalı.');
    }
    const vlans = new Uint8Array(maxVlan + 1);
    const ports = new Map();
    let port = null;
    let bannerEnd = '';

    for (const raw of text.split(/\r\n|\n|\r/)) {
      const line = raw.trim();
      if (bannerEnd) {
        if (line.includes(bannerEnd)) bannerEnd = '';
        continue;
      }
      if (!line) continue;
      if (line === '!') {
        port = null;
        continue;
      }
      if (/^\s/.test(raw)) {
        if (port) readPortCommand(port, line.toLowerCase().replace(/\s+/g, ' '));
        continue;
      }
      port = null;
      if (line === 'end') break;
      const banner = /^banner\s+\S+\s+(\^.|.)/i.exec(line);
      if (banner) {
        if (!line.slice(banner[0].length).includes(banner[1])) bannerEnd = banner[1];
        continue;
      }
      const vlan = /^vlan\s+(\d.*)$/i.exec(line);
      if (vlan) setVlanRanges(vlans, vlan[1], 1);
      const name = /^interface\s+((?:[a-z][a-z-]*)\d+(?:\/\d+)*)$/i.exec(line)?.[1];
      if (name) {
        port = ports.get(name.toLowerCase()) ?? newPort(name);
        ports.set(name.toLowerCase(), port);
        if (ports.size > maxPorts) {
          throw new InvalidConfig('Bir dosyada en fazla 1024 arayüz önizlenebilir.');
        }
      }
    }
    if (bannerEnd) throw new InvalidConfig('Dosyada kapanmamış bir Cisco banner bloğu var.');
    const configuredPorts = Array.from(ports.values()).filter(item => item.layer2);
    const vlanRanges = formatVlans(vlans);
    if (!configuredPorts.length && !vlanRanges) {
      throw new InvalidConfig('Cisco IOS/IOS XE port veya VLAN ayarı bulunamadı.');
    }
    return {ports: configuredPorts, vlans: vlanRanges};
  }

  function renderConfig(preview) {
    vlanList.textContent = preview.vlans || '—';
    const fragment = document.createDocumentFragment();
    for (const port of preview.ports) {
      const row = document.createElement('tr');
      const authentication = [
        port.control,
        port.dot1x ? '802.1X authenticator' : null,
        port.mab ? 'MAB' : null,
      ].filter(Boolean).join(', ');
      for (const value of [port.name, port.mode, port.access, port.native,
        port.allowed ? formatVlans(port.allowed) || 'Hiçbiri' : null, authentication]) {
        const cell = document.createElement('td');
        cell.textContent = value || '—';
        row.append(cell);
      }
      fragment.append(row);
    }
    rows.replaceChildren(fragment);
    rows.closest('table').hidden = !preview.ports.length;
    result.hidden = false;
    status.textContent = preview.ports.length + ' port önizlendi.';
  }

  function clearPreview() {
    ++request;
    status.textContent = '';
    vlanList.textContent = '';
    rows.replaceChildren();
    result.hidden = true;
  }

  function reset() {
    form.reset();
  }

  form.addEventListener('reset', clearPreview);
  fileInput.addEventListener('change', clearPreview);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!can('network.devices')) return;
    clearPreview();
    const activeRequest = request;
    const file = fileInput.files[0];
    if (!file) return;
    try {
      if (file.size > maxFileBytes) throw new InvalidConfig('Dosya en fazla 1 MB olabilir.');
      let text;
      try {
        text = new TextDecoder('utf-8', {fatal: true}).decode(await file.arrayBuffer());
      } catch {
        throw new InvalidConfig('Dosya okunamadı. UTF-8 düz metin çıktısı seçin.');
      }
      if (activeRequest !== request || !can('network.devices')) return;
      renderConfig(parseConfig(text));
    } catch (error) {
      if (activeRequest !== request || !can('network.devices')) return;
      status.textContent = error instanceof InvalidConfig ? error.message : 'Dosya önizlenemedi.';
    }
  });
  return {reset};
})();
