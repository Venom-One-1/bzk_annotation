'use strict';

// The cookie grants access to shared images. Personal data requests use this
// tab's confirmed name even when a second tab chooses another name.
const annotator = (() => {
  const campusDoctor = document.body.dataset.campusDoctor;
  const sessionKey = 'bzk-annotator-session-v1';
  const navigationKey = 'bzk-annotator-navigation-v1';
  let current;
  let pending;
  let renewing;

  function readStored(key) {
    try { return JSON.parse(sessionStorage.getItem(key)); }
    catch { return null; }
  }

  function remember(session) {
    sessionStorage.setItem(sessionKey, JSON.stringify(session));
    history.replaceState({...history.state, annotatorContext: session.contextId}, '');
    current = session;
    const badge = document.getElementById('current-annotator');
    badge.textContent = '标注者：' + session.username;
    badge.title = badge.textContent;
    badge.hidden = false;
  }

  function promptName(previous) {
    const dialog = document.createElement('dialog');
    dialog.id = 'annotator-dialog';
    dialog.setAttribute('aria-labelledby', 'annotator-heading');
    dialog.innerHTML = `<form novalidate>
      <h1 id="annotator-heading">请输入标注用户名</h1>
      <label for="annotator-name">用户名</label>
      <input id="annotator-name" name="username" autocomplete="off" autofocus>
      <p id="annotator-error" role="alert" hidden></p>
      <button id="annotator-enter" type="submit">进入标注</button>
    </form>`;
    document.body.append(dialog);
    const form = dialog.querySelector('form');
    const input = form.elements.username;
    const button = form.querySelector('button');
    const error = form.querySelector('[role="alert"]');
    if (previous) {
      dialog.querySelector('h1').textContent = '请确认用户名以继续标注';
      input.value = previous.username;
      input.readOnly = true;
    }
    const showError = message => {
      error.textContent = message;
      error.hidden = false;
      input.setAttribute('aria-describedby', error.id);
      input.focus();
    };
    input.addEventListener('input', () => { error.hidden = true; });
    dialog.addEventListener('cancel', event => event.preventDefault());
    dialog.showModal();
    return new Promise(resolve => {
      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (button.disabled) return;
        const username = input.value.trim();
        if (!username) return showError('请输入用户名');
        button.disabled = true;
        error.hidden = true;
        try {
          const response = await fetch('/api/annotator', {
            method: 'POST', cache: 'no-store', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({username})
          });
          const data = await response.json();
          if (!response.ok) throw new Error(data.error || '无法进入标注，请重试。');
          const contextId = previous?.contextId || Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
          remember({username: data.username, token: data.token, contextId});
          dialog.close();
          dialog.remove();
          resolve(current);
        } catch (failure) {
          showError(failure.message || '无法进入标注，请检查连接后重试。');
        } finally {
          button.disabled = false;
        }
      });
    });
  }

  function start() {
    if (pending) return pending;
    if (campusDoctor) {
      remember({username: campusDoctor, contextId: 'campus:' + campusDoctor});
      pending = Promise.resolve(current);
      return pending;
    }
    const session = readStored(sessionKey);
    const navigation = readStored(navigationKey);
    sessionStorage.removeItem(navigationKey);
    // Even if an opener copied its tab storage, a fresh visit has neither a
    // marked history entry nor an intended transition to this page.
    if (session?.token && (history.state?.annotatorContext === session.contextId ||
        (navigation?.contextId === session.contextId && navigation.target === location.href &&
         navigation.source === document.referrer))) {
      remember(session);
      pending = Promise.resolve(current);
    } else {
      pending = promptName();
    }
    return pending;
  }

  function markNavigation(target) {
    sessionStorage.setItem(navigationKey, JSON.stringify({
      source: location.href.split('#')[0], target: new URL(target, location.href).href, contextId: current.contextId
    }));
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!current || !link || event.defaultPrevented || event.button !== 0 || event.ctrlKey ||
        event.metaKey || event.shiftKey || event.altKey || link.hasAttribute('download') || link.target) return;
    if (link.origin === location.origin && ['/', '/research'].includes(link.pathname)) markNavigation(link.href);
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted && current && current.contextId !== readStored(sessionKey)?.contextId) location.reload();
  });

  async function personalFetch(url, options = {}) {
    await start();
    const headers = new Headers(options.headers);
    if (campusDoctor) {
      headers.set('X-BZK-Expected-Account', campusDoctor);
      return fetch(url, {...options, headers});
    }
    if (renewing) await renewing;
    const session = current;
    const send = token => {
      headers.set('Authorization', 'Bearer ' + token);
      return fetch(url, {...options, headers});
    };
    const response = await send(session.token);
    if (response.status !== 401) return response;
    // Resume pending writes only under their original name after a restart.
    if (session.token === current.token) {
      renewing ??= promptName(session).finally(() => { renewing = null; });
      await renewing;
    }
    return send(current.token);
  }

  return {
    start, fetch: personalFetch,
    get username() { return current.username; },
    navigate(target) {
      markNavigation(target);
      location.assign(target);
    }
  };
})();
