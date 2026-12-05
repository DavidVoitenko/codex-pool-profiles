'use strict';

const labels = window.POOL_LABELS;
const languageNames = {
  en: 'English',
  ru: 'Русский',
  uk: 'Українська',
  es: 'Español',
  pt: 'Português',
  de: 'Deutsch',
  fr: 'Français',
  it: 'Italiano',
  pl: 'Polski',
  nl: 'Nederlands',
  sv: 'Svenska',
  tr: 'Türkçe',
  hi: 'हिन्दी',
  fil: 'Filipino',
  id: 'Bahasa Indonesia',
};
const languageSelect = document.querySelector('#language');
const profileForm = document.querySelector('#profile-form');
const profileName = profileForm.elements.namedItem('label');
const profileId = profileForm.elements.namedItem('id');
const profileEnv = profileForm.elements.namedItem('api_key_env');
const editorTitle = document.querySelector('#profile-title');
const advancedSettings = document.querySelector('#profile-advanced');
const idHint = document.querySelector('#id-hint');
const saveButton = document.querySelector('#save-profile');
const cancelButton = document.querySelector('#cancel-edit');
const profilesElement = document.querySelector('#profiles');
const statusElement = document.querySelector('#status');
const cliInstallLink = document.querySelector('#cli-install');
const shutdownButton = document.querySelector('#shutdown');
const sessionKeyForm = document.querySelector('#session-key-form');
const sessionKeyProfile = document.querySelector('#session-key-profile');
const sessionKeyInput = document.querySelector('#session-key');
const storeKeyButton = document.querySelector('#store-key');
const clearKeyButton = document.querySelector('#clear-key');

let profiles = [];
let csrfToken = '';
let panelToken = loadPanelToken();
let language = 'en';
let busy = false;
let statusKey = '';
let editingId = '';
let profilesLoaded = false;
let languageWrite = Promise.resolve();
let runOptions = {};

for (const code of Object.keys(labels)) {
  const option = document.createElement('option');
  option.value = code;
  option.lang = code;
  option.textContent = languageNames[code] || code;
  languageSelect.append(option);
}

function label(key) {
  return labels[language][key] || labels.en[key];
}

function loadPanelToken() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const token = fragment.get('token') || '';
  if (location.hash) history.replaceState(null, '', location.pathname + location.search);
  if (/^[A-Za-z0-9_-]{1,128}$/.test(token)) {
    try {
      sessionStorage.setItem('codex-pool-panel-token', token);
    } catch {
      // The panel remains usable during this page load.
    }
    return token;
  }
  try {
    return sessionStorage.getItem('codex-pool-panel-token') || '';
  } catch {
    return '';
  }
}

function resetPanelSession() {
  panelToken = '';
  csrfToken = '';
  profiles = [];
  profilesLoaded = false;
  runOptions = {};
  sessionKeyProfile.replaceChildren();
  sessionKeyInput.value = '';
  resetEditor();
  renderProfiles();
  try {
    sessionStorage.removeItem('codex-pool-panel-token');
  } catch {
    // The credentials have been cleared from this page.
  }
}

function setLanguage(code) {
  language = Object.hasOwn(labels, code) ? code : 'en';
  document.documentElement.lang = language;
  document.title = label('title');
  languageSelect.value = language;
  for (const element of document.querySelectorAll('[data-label]')) {
    element.textContent = label(element.dataset.label);
  }
  updateEditor();
  renderProfiles();
  updateActions();
  setStatus(statusKey);
}

function setStatus(key) {
  statusKey = key;
  statusElement.dataset.state = key;
  statusElement.textContent = key ? (label(key) || key) : '';
  cliInstallLink.hidden = key !== 'missing_cli';
}

function button(key, action) {
  const element = document.createElement('button');
  element.type = 'button';
  element.textContent = label(key);
  element.addEventListener('click', () => {
    if (!busy && csrfToken) action();
  });
  return element;
}

function updateEditor() {
  editorTitle.textContent = label(editingId ? 'editTitle' : 'createTitle');
  saveButton.textContent = label(editingId ? 'save' : 'create');
  cancelButton.hidden = !editingId;
  idHint.hidden = Boolean(editingId);
  if (editingId) profileId.removeAttribute('aria-describedby');
  else profileId.setAttribute('aria-describedby', idHint.id);
  profileId.readOnly = busy || Boolean(editingId);
}

function resetEditor() {
  editingId = '';
  profileForm.reset();
  advancedSettings.open = false;
  updateEditor();
}

function editProfile(profile) {
  editingId = profile.id;
  profileId.value = profile.id;
  profileName.value = profile.label;
  profileEnv.value = profile.api_key_env;
  advancedSettings.open = Boolean(profile.api_key_env);
  updateEditor();
  profileName.focus();
}

function paragraph(key) {
  const element = document.createElement('p');
  element.textContent = label(key);
  return element;
}

function cliInstructions(id) {
  const details = document.createElement('details');
  details.className = 'profile-cli';
  const summary = document.createElement('summary');
  summary.textContent = label('useProfile');
  details.append(summary, paragraph('cliHelp'));
  const install = cliInstallLink.cloneNode(true);
  install.removeAttribute('id');
  install.hidden = false;
  details.append(install);

  const platform = (navigator.userAgentData?.platform || navigator.platform).toLowerCase();
  const windows = platform.startsWith('win');
  const quote = (argument) => windows
    ? "'" + argument.replace(/['‘’]/g, '$&$&') + "'"
    : "'" + argument.replace(/'/g, "'\\''") + "'";
  const options = [];
  if (runOptions.data_dir) options.push(quote('--data-dir=' + runOptions.data_dir));
  if (typeof runOptions.codex_path === 'string') {
    options.push(quote('--codex-path=' + runOptions.codex_path));
  }
  const appendCommand = (executable) => {
    const line = document.createElement('pre');
    line.className = 'cli-command';
    const command = document.createElement('code');
    command.textContent = [executable, ...options, 'run', id].join(' ');
    line.append(command);
    details.append(line);
  };
  appendCommand('codex-pool');
  details.append(paragraph('cliPortable'));
  if (platform.startsWith('mac')) {
    appendCommand('"./Codex Pool Profiles.app/Contents/MacOS/Codex Pool Profiles"');
  } else if (windows) {
    details.append(paragraph('cliWindows'));
    appendCommand('.\\codex-pool-cli-windows-x64.exe');
    appendCommand('.\\codex-pool-cli-windows-arm64.exe');
  } else {
    appendCommand('./codex-pool');
  }
  details.append(paragraph('cliCwd'));
  return details;
}

function renderProfiles() {
  const openProfiles = new Set(
    Array.from(
      profilesElement.querySelectorAll('.profile-cli[open]'),
      (details) => details.parentElement.id
    )
  );
  profilesElement.replaceChildren();
  if (!profilesLoaded) return;
  if (!profiles.length) {
    profilesElement.append(paragraph('empty'));
    return;
  }
  const list = document.createElement('ul');
  for (const profile of profiles) {
    const item = document.createElement('li');
    item.id = 'profile-' + profile.id;
    item.className = 'profile-item';
    const title = document.createElement('div');
    title.className = 'profile-heading';
    const heading = document.createElement('strong');
    heading.id = 'profile-name-' + profile.id;
    heading.dir = 'auto';
    heading.textContent = profile.label;
    const metadata = document.createElement('code');
    metadata.textContent = profile.api_key_env
      ? `${profile.id} · ${profile.api_key_env}`
      : profile.id;
    title.append(heading, metadata);
    if (profile.hasSessionKey) {
      const sessionKey = document.createElement('small');
      sessionKey.className = 'profile-session-key';
      sessionKey.textContent = label('hasSessionKey');
      title.append(sessionKey);
    }
    const actions = document.createElement('div');
    actions.className = 'profile-actions';
    const open = button('openCodex', () => run(() => runCodexAction('open', profile.id), 'opening'));
    const signIn = button('login', () => run(() => runCodexAction('login', profile.id)));
    const check = button('status', () => run(() => runCodexAction('status', profile.id)));
    const edit = button('edit', () => editProfile(profile));
    open.className = 'profile-open';
    signIn.className = 'profile-sign-in';
    edit.className = 'profile-edit';
    for (const action of [open, signIn, check, edit]) {
      action.setAttribute('aria-describedby', heading.id);
      actions.append(action);
    }
    const instructions = cliInstructions(profile.id);
    instructions.open = openProfiles.has(item.id);
    item.append(title, actions, instructions);
    list.append(item);
  }
  profilesElement.append(list);
}

async function request(path, data) {
  const options = {
    cache: 'no-store',
    credentials: 'same-origin',
    headers: { 'X-Panel-Token': panelToken },
  };
  if (data !== undefined) {
    options.method = 'POST';
    options.headers['Content-Type'] = 'application/json';
    options.headers['X-CSRF-Token'] = csrfToken;
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  if (response.status === 403) {
    resetPanelSession();
    throw new Error('open_panel');
  }
  const payload = await response.json();
  if (!response.ok) {
    throw new Error(Object.hasOwn(labels.en, payload.error) ? payload.error : 'error');
  }
  return payload;
}

async function refreshProfiles() {
  const payload = await request('/api/profiles');
  profiles = payload.profiles;
  runOptions = payload.run_options;
  profilesLoaded = true;
  csrfToken = payload.csrf_token;
  const selection = sessionKeyProfile.value;
  sessionKeyProfile.replaceChildren();
  for (const profile of profiles) {
    const option = document.createElement('option');
    option.value = profile.id;
    option.textContent = `${profile.label} (${profile.id})`;
    sessionKeyProfile.append(option);
  }
  if (profiles.some((profile) => profile.id === selection)) {
    sessionKeyProfile.value = selection;
  }
  renderProfiles();
  return payload.language;
}

function updateActions() {
  languageSelect.disabled = busy && !profilesLoaded;
  profileName.readOnly = profileEnv.readOnly = busy;
  profileId.readOnly = busy || Boolean(editingId);
  saveButton.disabled = shutdownButton.disabled = busy || !csrfToken;
  cancelButton.disabled = busy;
  sessionKeyProfile.disabled = sessionKeyInput.disabled = storeKeyButton.disabled =
    clearKeyButton.disabled = busy || !csrfToken || !profiles.length;
  for (const action of profilesElement.querySelectorAll('.profile-actions button')) {
    action.setAttribute('aria-disabled', String(busy || !csrfToken));
  }
}

async function run(action, working = 'working') {
  if (busy) return;
  busy = true;
  updateActions();
  setStatus(working);
  try {
    await action();
  } catch (error) {
    setStatus(Object.hasOwn(labels.en, error.message) ? error.message : 'error');
  } finally {
    busy = false;
    updateActions();
  }
}

async function runCodexAction(action, id) {
  const result = await request('/api/' + action, { id });
  if (result.status === 'terminal_unavailable') {
    document.getElementById('profile-' + id).querySelector('.profile-cli').open = true;
  }
  setStatus(result.status);
}

function availableProfileId(name) {
  let base = name.normalize('NFKD').replace(/\p{M}/gu, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40).replace(/-$/, '');
  if (!base) base = 'profile';
  if (/^(aux|con|nul|prn|com[1-9]|lpt[1-9])$/.test(base)) base += '-profile';
  const ids = new Set(profiles.map((profile) => profile.id));
  let candidate = base;
  for (let number = 2; ids.has(candidate); number += 1) {
    const suffix = '-' + number;
    candidate = base.slice(0, 40 - suffix.length) + suffix;
  }
  return candidate;
}

profileForm.addEventListener('submit', (event) => {
  event.preventDefault();
  if (busy || !csrfToken) return;
  const name = profileName.value.trim();
  if (!name) {
    setStatus('nameRequired');
    profileName.focus();
    return;
  }
  const manualId = profileId.value.trim();
  const creating = !editingId;
  const data = {
    id: editingId || manualId || availableProfileId(name),
    label: name,
    api_key_env: profileEnv.value.trim(),
  };
  if (creating) data.mode = 'create';
  run(async () => {
    let result;
    try {
      result = await request('/api/profiles', data);
    } catch (error) {
      if (error.message !== 'idTaken') throw error;
      if (manualId) {
        advancedSettings.open = true;
        profileId.focus();
        throw error;
      }
      await refreshProfiles();
      data.id = availableProfileId(name);
      result = await request('/api/profiles', data);
    }
    resetEditor();
    await refreshProfiles();
    setStatus(creating ? 'created' : 'saved');
    const item = document.getElementById('profile-' + result.profile.id);
    item?.querySelector(creating ? '.profile-sign-in' : '.profile-edit').focus();
  });
});

cancelButton.addEventListener('click', () => {
  const item = document.getElementById('profile-' + editingId);
  resetEditor();
  item?.querySelector('.profile-edit').focus();
});

function changeSessionKey(key) {
  const id = sessionKeyProfile.value;
  sessionKeyInput.value = '';
  run(async () => {
    await request('/api/key', { id, key });
    await refreshProfiles();
    setStatus(key ? 'keyStored' : 'keyCleared');
  });
}

sessionKeyForm.addEventListener('submit', (event) => {
  event.preventDefault();
  changeSessionKey(sessionKeyInput.value);
});
clearKeyButton.addEventListener('click', () => changeSessionKey(''));

shutdownButton.addEventListener('click', () => run(async () => {
  await request('/api/shutdown', {});
  resetPanelSession();
  setStatus('stopped');
}));

window.addEventListener('hashchange', () => {
  if (location.hash) location.reload();
});

languageSelect.addEventListener('change', () => {
  setLanguage(languageSelect.value);
  try {
    localStorage.setItem('codex-pool-language', language);
  } catch {
    // Language selection still works when storage is disabled.
  }
  const selected = language;
  languageWrite = languageWrite.then(async () => {
    if (csrfToken && selected === language) {
      await request('/api/preferences', { language: selected });
    }
  }).catch((error) => {
    if (!busy) {
      setStatus(Object.hasOwn(labels.en, error.message) ? error.message : 'error');
      updateActions();
    }
  });
});

function preferredLanguage() {
  try {
    const saved = localStorage.getItem('codex-pool-language');
    if (saved && Object.hasOwn(labels, saved)) return saved;
  } catch {
    // Use the browser language when storage is disabled.
  }
  return navigator.languages
    .map((locale) => locale.toLowerCase().split('-')[0])
    .find((code) => Object.hasOwn(labels, code)) || 'en';
}

document.querySelector('#gateway-url').textContent = location.origin + '/v1';
setLanguage(preferredLanguage());
if (panelToken) {
  run(async () => {
    const saved = await refreshProfiles();
    if (saved && Object.hasOwn(labels, saved)) setLanguage(saved);
    setStatus('');
  });
} else {
  setStatus('open_panel');
}
