'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const playwright = process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES
  ? path.join(process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES, 'playwright') : 'playwright';
const {chromium} = require(playwright);

const fixture = [
  'import sys',
  'from pathlib import Path',
  'from kaname.server import DevelopmentServer',
  'from tests.helpers import config',
  'from tools.linux_initialize import create_web_certificate',
  'root = Path(sys.argv[1])',
  'create_web_certificate(root, "authwire.lab.example", "127.0.0.1")',
  'server = DevelopmentServer(root/"state", 0, tls_cert=root/"web.crt", tls_key=root/"web.key")',
  'server.store.save(0, config=config())',
  'token, _ = server.admin.login("admin", "Kaname")',
  'actor = server.admin.authenticate(token)',
  'for revision, name, resource in [(0, "inventory-reader", "network.devices"), (2, "audit-reader", "audit.events")]:',
  '    profile = server.admin.save_profile(actor, {"expected_revision": revision, "profile": {"id": "", "name": name, "mode": "Custom", "grants": {resource: "read"}}})',
  '    server.admin.save_user(actor, {"expected_revision": revision+1, "user": {"id": "", "username": name, "password": "FixturePassword94", "profile_id": profile, "enabled": True}})',
  'print(server.server_port, flush=True)',
  'server.serve_forever()',
].join('\n');

const example = [
  'Building configuration...',
  'version 17.9',
  'vlan 10, 20-22',
  ' name Ofis',
  '!',
  'interface GigabitEthernet1/0/6',
  ' description <img src="/unexpected" onerror="alert(1)">',
  ' switchport mode access',
  ' switchport access vlan 20',
  ' authentication port-control auto',
  ' mab',
  ' dot1x pae authenticator',
  '!',
  'interface GigabitEthernet1/0/48',
  ' switchport mode trunk',
  ' switchport trunk native vlan 10',
  ' switchport trunk allowed vlan 10,20-22',
  ' switchport trunk allowed vlan add 25',
  ' switchport trunk allowed vlan remove 21',
  '!',
  'interface Port-channel1',
  ' switchport mode trunk',
  ' switchport trunk allowed vlan except 1-4093',
  '!',
  'interface Port-channel2',
  ' switchport mode trunk',
  ' switchport trunk allowed vlan none',
  '!',
  'interface Vlan20',
  ' ip address 192.0.2.1 255.255.255.0',
  '!',
  'banner motd ^C',
  'interface GigabitEthernet9/9/9',
  ' switchport mode access',
  '^C',
  'radius server AuthWire',
  ' key 0 unique-fixture-secret-never-upload',
  'end',
].join('\r\n');

async function signIn(page, name) {
  await page.locator('#login-user').fill(name);
  await page.locator('#login-password').fill('FixturePassword94');
  await page.locator('#unlock').click();
  await page.locator('#workspace').waitFor({state: 'visible'});
}

async function run() {
  const root = path.resolve(__dirname, '..');
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'authwire-switch-import-'));
  const python = process.env.CODEX_PRIMARY_RUNTIME_PYTHON || process.env.KANAME_PYTHON || 'python3';
  const server = spawn(python, ['-B', '-u', '-c', fixture, temp], {cwd: root});
  let log = '';
  let browser;
  server.stderr.on('data', data => log += String(data));
  try {
    const port = await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error('Fixture did not start: ' + log)), 12000);
      server.once('error', error => { clearTimeout(timeout); reject(error); });
      server.once('exit', code => { clearTimeout(timeout); reject(new Error('Fixture exited: ' + code + '\n' + log)); });
      server.stdout.once('data', data => { clearTimeout(timeout); resolve(Number(String(data).trim())); });
    });
    browser = await chromium.launch({executablePath: process.env.KANAME_CHROMIUM});
    const page = await browser.newPage({ignoreHTTPSErrors: true});
    const mutations = [];
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      if (request.method() !== 'GET' && !new URL(request.url()).pathname.startsWith('/api/auth/')) {
        mutations.push(request.method() + ' ' + request.url());
      }
      assert.ok(!request.url().includes('unique-fixture-secret-never-upload'));
      assert.ok(!request.postData()?.includes('unique-fixture-secret-never-upload'));
    });
    await page.goto('https://127.0.0.1:' + port);
    await signIn(page, 'inventory-reader');
    await page.locator('#nav-items-access').evaluate(node => {
      if (node.hidden) node.parentElement.querySelector('.nav-heading').click();
    });
    await page.locator('[data-view="network-devices"]').click();
    await page.locator('#switch-import summary').click();

    const input = page.locator('#switch-import-file');
    const result = page.locator('#switch-import-result');
    const status = page.locator('#switch-import-status');
    const submit = page.locator('#switch-import-form button[type=submit]');
    async function preview(contents, name = 'running-config.txt') {
      await input.setInputFiles({name, mimeType: 'text/plain', buffer: Buffer.from(contents)});
      await submit.click();
      await page.waitForFunction(() => Boolean(document.getElementById('switch-import-status').textContent));
    }

    await preview(example);
    assert.equal(await status.textContent(), '4 port önizlendi.');
    assert.equal(await page.locator('#switch-import-vlans').textContent(), '10, 20–22');
    const portRows = page.locator('#switch-import-ports tr');
    assert.deepEqual(await portRows.nth(0).locator('td').allTextContents(),
      ['GigabitEthernet1/0/6', 'access', '20', '—', '—', 'auto, 802.1X authenticator, MAB']);
    assert.deepEqual(await portRows.nth(1).locator('td').allTextContents(),
      ['GigabitEthernet1/0/48', 'trunk', '—', '10', '10, 20, 22, 25', '—']);
    assert.equal(await portRows.nth(2).locator('td').nth(4).textContent(), '4094');
    assert.equal(await portRows.nth(3).locator('td').nth(4).textContent(), 'Hiçbiri');
    assert.equal(await result.locator('img').count(), 0);
    assert.ok(!(await result.textContent()).includes('unique-fixture-secret-never-upload'));

    for (const [data, expected] of [
      ['vlan 4095\nend\n', /1–4094/],
      ['vlan 40-10\n', /VLAN aralığı/],
      ['unrelated file', /bulunamadı/],
      ['banner motd #\nint GigabitEthernet1\n', /kapanmamış/],
      [Buffer.from([0xff, 0xfe]), /UTF-8/],
      [Buffer.alloc(1024 * 1024 + 1, 'x'), /1 MB/],
    ]) {
      await preview(data);
      assert.match(await status.textContent(), expected);
      assert.ok(await result.isHidden());
      assert.equal(await portRows.count(), 0);
    }
    await preview('vlan 110\nend\n');
    assert.ok(await result.isVisible());
    assert.equal(await page.locator('#switch-import-vlans').textContent(), '110');
    assert.ok(await result.locator('table').isHidden());

    await page.locator('#switch-import-form button[type=reset]').click();
    assert.ok(await result.isHidden());
    assert.equal(await input.inputValue(), '');
    await preview(example);
    await page.locator('#account-toggle').click();
    await page.locator('#logout').click();
    await page.locator('#login-form').waitFor({state: 'visible'});
    assert.equal(await input.inputValue(), '');
    assert.equal(await portRows.count(), 0);
    await signIn(page, 'audit-reader');
    assert.ok(await page.locator('[data-view="network-devices"]').isHidden());
    assert.deepEqual(mutations, []);
    assert.deepEqual(errors, []);
    console.log('Switch import passed: HTTPS and permissions, VLAN/port preview, file validation, no uploads, clear and logout.');
  } finally {
    if (browser) await browser.close();
    if (server.exitCode === null && server.signalCode === null && server.pid) {
      const exited = once(server, 'exit');
      server.kill();
      await exited;
    }
    fs.rmSync(temp, {recursive: true, force: true});
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
