/**
 * Teacher accounts through Firebase Authentication: email and password, or Google.
 *
 * The server sends the Firebase settings (public, not secrets) in /auth/status. After a
 * Firebase sign-in, the ID token is swapped for the app's own session cookie.
 * The Firebase library loads only on the sign-in page.
 */

let ready = null;

/** Start Firebase once, with the settings from the server. */
export function startFirebase(settings) {
  if (!ready) {
    ready = Promise.all([import('firebase/app'), import('firebase/auth')]).then(([app, auth]) => {
      const firebaseApp = app.getApps()[0] || app.initializeApp(settings);
      return { auth, instance: auth.getAuth(firebaseApp) };
    });
  }
  return ready;
}

async function firebase() {
  if (!ready) throw new Error('Sign-in is not ready yet.');
  return ready;
}

export async function signInWithEmail(email, password) {
  const { auth, instance } = await firebase();
  return (await auth.signInWithEmailAndPassword(instance, email, password)).user;
}

export async function createAccount(email, password) {
  const { auth, instance } = await firebase();
  return (await auth.createUserWithEmailAndPassword(instance, email, password)).user;
}

export async function sendReset(email) {
  const { auth, instance } = await firebase();
  await auth.sendPasswordResetEmail(instance, email);
}

export async function signInWithGoogle() {
  const { auth, instance } = await firebase();
  const provider = new auth.GoogleAuthProvider();
  provider.setCustomParameters({ prompt: 'select_account' });
  return (await auth.signInWithPopup(instance, provider)).user;
}

/** Call back once with the account Firebase remembers in this browser, or null. */
export async function rememberedUser() {
  const { auth, instance } = await firebase();
  await auth.setPersistence(instance, auth.browserLocalPersistence);
  return new Promise((resolve) => {
    const stop = auth.onAuthStateChanged(instance, (user) => {
      stop();
      resolve(user);
    });
  });
}

/** Sign out of Firebase too, so the next visit starts at the sign-in page. Never throws. */
export async function signOutOfFirebase() {
  try {
    if (!ready) return;
    const { auth, instance } = await ready;
    await auth.signOut(instance);
  } catch {
    // Signed out of the app already; Firebase forgets on its own later.
  }
}

/** Firebase's error codes, in words a teacher can act on. Empty for a closed Google window. */
export function signInErrorText(error) {
  const code = error?.code || '';
  const words = {
    'auth/invalid-credential': 'That email or password is not right.',
    'auth/wrong-password': 'That email or password is not right.',
    'auth/user-not-found': 'There is no account with that email. Create one first.',
    'auth/invalid-email': 'That email address does not look right.',
    'auth/email-already-in-use': 'An account with this email already exists. Sign in instead.',
    'auth/weak-password': 'Use a password of at least 6 characters.',
    'auth/missing-password': 'Enter your password.',
    'auth/too-many-requests': 'Too many tries. Wait a few minutes, or reset your password.',
    'auth/network-request-failed': 'Could not reach the sign-in service. Check your internet connection.',
    'auth/operation-not-allowed': 'This way of signing in is switched off in Firebase. Turn it on under Authentication > Sign-in method.',
    'auth/unauthorized-domain': 'This website is not allowed to sign in yet. Add it in Firebase under Authentication > Settings > Authorized domains.',
    'auth/popup-blocked': 'The browser blocked the Google window. Allow pop-ups for this site and try again.',
    'auth/popup-closed-by-user': '',
    'auth/cancelled-popup-request': '',
  };
  if (code in words) return words[code];
  return error?.message || 'Sign-in did not work. Please try again.';
}
