import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, Check, Eye, EyeOff } from 'lucide-react';
import api from '../api';
import { Button, errorText } from '../components/ui';
import Logo from '../components/Logo';

const STEPS = [
  'Add the question paper and approve its marks',
  'Upload the answer sheets: each one is read and marked for you',
  'Check the flagged answers beside the scanned page',
  'Optional: calibrate with one sheet you marked',
  'Approve. Only then is a sheet final',
];

const GOOGLE_SCRIPT = 'https://accounts.google.com/gsi/client';

/** Load Google's sign-in script once. Resolves to window.google, or rejects if it cannot load. */
function loadGoogle() {
  if (window.google?.accounts?.id) return Promise.resolve(window.google);
  return new Promise((resolve, reject) => {
    let script = document.querySelector(`script[src="${GOOGLE_SCRIPT}"]`);
    if (!script) {
      script = document.createElement('script');
      script.src = GOOGLE_SCRIPT;
      script.async = true;
      document.head.appendChild(script);
    }
    script.addEventListener('load', () => resolve(window.google));
    script.addEventListener('error', reject);
  });
}

/** The "Sign in with Google" button. Shown only when the server has Google sign-in set up. */
function GoogleSignIn({ onLoginSuccess, onError }) {
  const box = useRef(null);
  const [clientId, setClientId] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.authStatus().then((s) => { if (live) setClientId(s.google_client_id || ''); }).catch(() => {});
    return () => { live = false; };
  }, []);

  useEffect(() => {
    if (!clientId) return undefined;
    let live = true;
    loadGoogle().then((google) => {
      if (!live || !box.current) return;
      google.accounts.id.initialize({
        client_id: clientId,
        callback: async ({ credential }) => {
          try {
            setBusy(true);
            onError('');
            await api.googleLogin(credential);
            onLoginSuccess();
          } catch (err) {
            onError(err.response ? errorText(err) : 'Could not reach the server. Is the backend running?');
          } finally {
            setBusy(false);
          }
        },
      });
      google.accounts.id.renderButton(box.current, {
        theme: document.documentElement.dataset.theme === 'dark' ? 'filled_black' : 'outline',
        size: 'large',
        shape: 'pill',
        text: 'signin_with',
        width: box.current.offsetWidth || 320,
      });
    }).catch(() => onError('Google sign-in could not load. Use the password instead.'));
    return () => { live = false; };
  }, [clientId, onLoginSuccess, onError]);

  if (!clientId) return null;
  return (
    <div className="mt-5">
      <div className="flex items-center gap-3 text-[13px] text-muted" aria-hidden="true">
        <span className="h-px flex-1 bg-line" />or<span className="h-px flex-1 bg-line" />
      </div>
      <div ref={box} className={busy ? 'mt-4 flex justify-center opacity-60' : 'mt-4 flex justify-center'} />
    </div>
  );
}

/** Every start of the app begins here: the left page explains, the right page signs in. */
export default function Login({ onLoginSuccess }) {
  const [password, setPassword] = useState('');
  const [show, setShow] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  const handleSubmit = async (event) => {
    event.preventDefault();
    try {
      setLoading(true);
      setError('');
      await api.login(password);
      onLoginSuccess();
    } catch (err) {
      setError(err.response ? errorText(err) : 'Could not reach the server. Is the backend running?');
      setAttempt((value) => value + 1);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="grid min-h-dvh place-items-center px-4 py-10">
      <div className="notebook page-enter w-full max-w-4xl">
        <section className="notebook-page notebook-left hidden md:block">
          <p className="text-[13px] font-semibold tracking-wide text-primary uppercase">How it works</p>
          <h2 className="mt-2 text-[2.1rem] leading-tight">
            Mark faster. <span className="highlight">Stay in charge</span> of every mark.
          </h2>
          <ol className="mt-7 space-y-3.5">
            {STEPS.map((step, index) => (
              <li key={step} className="rise flex items-start gap-3" style={{ '--i': index + 2 }}>
                <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-md border-2 border-primary text-primary">
                  <Check size={14} strokeWidth={3} aria-hidden="true" />
                </span>
                <span className="font-display text-lg leading-snug">{step}</span>
              </li>
            ))}
          </ol>
        </section>

        <div className="notebook-spine hidden md:block" aria-hidden="true" />

        <section className="notebook-page notebook-right">
          <form onSubmit={handleSubmit} className="mx-auto w-full max-w-sm">
            <div className="mb-8 flex items-center gap-3">
              <Logo size={46} />
              <span className="font-display text-3xl leading-none">AutoGrade</span>
            </div>

            <h1 className="text-[2rem]">Welcome back</h1>
            <p className="mt-1 text-muted">Enter the teacher password to open the notebook.</p>

            <div key={attempt} className={attempt > 0 ? 'shake mt-6' : 'mt-6'}>
              <label htmlFor="password" className="label">Password</label>
              <div className="relative">
                <input
                  id="password"
                  type={show ? 'text' : 'password'}
                  autoComplete="current-password"
                  autoFocus
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  aria-invalid={Boolean(error)}
                  aria-describedby={error ? 'password-error' : undefined}
                  className="input pr-11"
                />
                <button
                  type="button"
                  onClick={() => setShow(!show)}
                  aria-label={show ? 'Hide password' : 'Show password'}
                  aria-pressed={show}
                  className="icon-btn absolute top-0.5 right-0.5"
                >
                  {show ? <EyeOff size={17} aria-hidden="true" /> : <Eye size={17} aria-hidden="true" />}
                </button>
              </div>
              {error && <p id="password-error" role="alert" className="fade mt-2 text-sm font-medium text-bad">{error}</p>}
            </div>

            <Button type="submit" variant="primary" size="lg" loading={loading} className="mt-5 w-full">
              {loading ? 'Signing in' : 'Sign in'}
              {!loading && <ArrowRight size={17} aria-hidden="true" />}
            </Button>
            <GoogleSignIn onLoginSuccess={onLoginSuccess} onError={setError} />
            <p className="mt-4 text-center text-[13px] text-muted">
              You sign in again each time the app starts.
            </p>
          </form>
        </section>
      </div>
    </div>
  );
}
