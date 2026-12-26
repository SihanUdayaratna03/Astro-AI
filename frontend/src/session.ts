// Who is signed in, read from the login token. The server still checks the token
// itself on every request; this only decides which saved chats to show.
function readUser(): string | null {
  const token = localStorage.getItem('token');
  if (!token) return null;
  try {
    const part = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const { sub, exp } = JSON.parse(atob(part));
    if (typeof sub === 'string' && exp * 1000 > Date.now()) return sub;
  } catch { /* not a token we can read */ }
  localStorage.removeItem('token'); // expired or broken: show the login page
  return null;
}

export const currentUser = readUser();

/** The name under which this user's data is saved, so people who share a browser don't see each other's chats. */
export function userKey(name: string): string {
  return `${name}:${currentUser ?? ''}`;
}

// Chats used to be saved under one name for everybody. Give them to whoever is signed in now.
for (const name of ['astro_conversations', 'astro_active_conversation_id']) {
  const old = localStorage.getItem(name);
  if (old === null || !currentUser) continue;
  if (localStorage.getItem(userKey(name)) === null) localStorage.setItem(userKey(name), old);
  localStorage.removeItem(name);
}

// Reloading starts the app again with only the new user's data in memory.
export function signIn(token: string) {
  localStorage.setItem('token', token);
  window.location.reload();
}

export function signOut() {
  localStorage.removeItem('token');
  window.location.reload();
}
