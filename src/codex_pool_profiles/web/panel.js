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
const saveButton = profileForm.querySelector('button');
const profilesElement = document.querySelector('#profiles');
const statusElement = document.querySelector('#status');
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
  sessionKeyProfile.replaceChildren();
  sessionKeyInput.value = '';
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
  renderProfiles();
  setStatus(statusKey);
}

function setStatus(key) {
  statusKey = key;
  statusElement.textContent = key ? (label(key) || key) : '';
}

function button(key, action) {
  const element = document.createElement('button');
  element.type = 'button';
  element.textContent = label(key);
  element.addEventListener('click', action);
  return element;
}

function renderProfiles() {
  profilesElement.replaceChildren();
  if (!profiles.length) {
    const empty = document.createElement('p');
    empty.textContent = label('empty');
    profilesElement.append(empty);
    return;
  }
  const list = document.createElement('ul');
  for (const profile of profiles) {
    const item = document.createElement('li');
    const heading = document.createElement('strong');
    heading.textContent = profile.label;
    const metadata = document.createElement('code');
    metadata.textContent = profile.api_key_env
      ? `${profile.id} · ${profile.api_key_env}`
      : profile.id;
    const edit = button('edit', () => {
      profileForm.elements.namedItem('id').value = profile.id;
      profileForm.elements.namedItem('label').value = profile.label;
      profileForm.elements.namedItem('api_key_env').value = profile.api_key_env;
      profileForm.elements.namedItem('label').focus();
    });
    const signIn = button('login', () => run(() => runCodexAction('login', profile.id)));
    const check = button('status', () => run(() => runCodexAction('status', profile.id)));
    signIn.disabled = check.disabled = busy || !csrfToken;
    item.append(heading, ' ', metadata, ' ', edit, ' ', signIn, ' ', check);
    if (profile.hasSessionKey) item.append(' · ', label('hasSessionKey'));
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
}

function updateActions() {
  saveButton.disabled = shutdownButton.disabled = busy || !csrfToken;
  storeKeyButton.disabled = clearKeyButton.disabled = busy || !csrfToken || !profiles.length;
  renderProfiles();
}

async function run(action) {
  if (busy) return;
  busy = true;
  updateActions();
  setStatus('working');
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
  setStatus(result.status);
}

profileForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(profileForm));
  run(async () => {
    await request('/api/profiles', data);
    profileForm.reset();
    await refreshProfiles();
    setStatus('saved');
  });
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
});

function preferredLanguage() {
  try {
    const saved = localStorage.getItem('codex-pool-language');
    if (saved && Object.hasOwn(labels, saved)) return saved;
  } catch {
    // Use the browser language when storage is disabled.
  }
  return navigator.language.split('-')[0];
}

document.querySelector('#gateway-url').textContent = location.origin + '/v1';
setLanguage(preferredLanguage());
if (panelToken) {
  run(async () => {
    await refreshProfiles();
    setStatus('');
  });
} else {
  setStatus('open_panel');
}
