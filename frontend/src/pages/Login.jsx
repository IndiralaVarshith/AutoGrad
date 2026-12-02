import React, { useEffect, useState } from 'react';
import { ArrowRight, Check, Eye, EyeOff, Loader2 } from 'lucide-react';
import api from '../api';
import { Button, errorText } from '../components/ui';
import Logo from '../components/Logo';
import {
  createAccount, rememberedUser, sendReset, signInErrorText, signInWithEmail, signInWithGoogle, startFirebase,
} from '../firebaseAuth';

const STEPS = [
  'Add the question paper and approve its marks',
  'Upload the answer sheets: each one is read and marked for you',
  'Check the flagged answers beside the scanned page',
  'Optional: calibrate with one sheet you marked',
  'Approve. Only then is a sheet final',
];

const TEXT = {
  signin: { title: 'Welcome back', lead: 'Sign in to your AutoGrade account.', button: 'Sign in', busy: 'Signing in' },
  signup: { title: 'Create an account', lead: 'Your exams and marks stay in your own account.', button: 'Create account', busy: 'Creating account' },
  reset: { title: 'Reset your password', lead: 'We will email you a link to choose a new password.', button: 'Send the link', busy: 'Sending' },
};

function GoogleMark() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.3-.4-3.5z" />
      <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.3-.4-3.5z" />
    </svg>
  );
}

/** Every visit begins here: the left page explains, the right page signs in. */
export default function Login({ onLoginSuccess }) {
  const [mode, setMode] = useState('signin');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [show, setShow] = useState(false);
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [attempt, setAttempt] = useState(0);
  // 'starting' while the settings load, 'ready' to sign in, 'off' when the server has none.
  const [state, setState] = useState('starting');

  const failed = (message) => {
    setError(message);
    if (message) setAttempt((value) => value + 1);
  };

  /** Swap the Firebase sign-in for the app's session, then open the app. */
  const openApp = async (user) => {
    try {
      await api.startSession(await user.getIdToken());
      onLoginSuccess();
    } catch (err) {
      failed(err.response ? errorText(err) : 'Could not reach the server. Is the backend running?');
    }
  };

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const status = await api.authStatus();
        if (!status.firebase?.apiKey) {
          if (live) setState('off');
          return;
        }
        await startFirebase(status.firebase);
        // Still signed in to Firebase in this browser (the server restarted, say): go straight in.
        const user = await rememberedUser();
        if (!live) return;
        if (user) {
          setLoading(true);
          await openApp(user);
          if (live) setLoading(false);
        }
        if (live) setState('ready');
      } catch {
        if (live) {
          setState('ready');
          failed('Could not reach the server. Is the backend running?');
        }
      }
    })();
    return () => { live = false; };
    // Runs once, when the page opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const switchTo = (next) => {
    setMode(next);
    setError('');
    setNotice('');
  };

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError('');
    setNotice('');
    setLoading(true);
    try {
      if (mode === 'reset') {
        await sendReset(email.trim());
        setNotice(`If an account exists for ${email.trim()}, a reset link is on its way. Check your inbox.`);
        setMode('signin');
      } else {
        const user = mode === 'signup'
          ? await createAccount(email.trim(), password)
          : await signInWithEmail(email.trim(), password);
        await openApp(user);
      }
    } catch (err) {
      failed(signInErrorText(err));
    } finally {
      setLoading(false);
    }
  };

  const handleGoogle = async () => {
    setError('');
    setNotice('');
    setGoogleLoading(true);
    try {
      await openApp(await signInWithGoogle());
    } catch (err) {
      failed(signInErrorText(err));
    } finally {
      setGoogleLoading(false);
    }
  };

  const text = TEXT[mode];
  const busy = loading || googleLoading || state === 'starting';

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
          <div className="mx-auto w-full max-w-sm">
            <div className="mb-8 flex items-center gap-3">
              <Logo size={46} />
              <span className="font-display text-3xl leading-none">AutoGrade</span>
            </div>

            <h1 className="text-[2rem]">{text.title}</h1>
            <p className="mt-1 text-muted">{text.lead}</p>

            {state === 'off' ? (
              <p role="alert" className="mt-6 rounded-xl bg-warn-soft px-3.5 py-3 text-sm">
                Sign-in is not set up on the server yet. Add FIREBASE_WEB_API_KEY to the backend settings.
              </p>
            ) : (
              <>
                <form onSubmit={handleSubmit} noValidate={false}>
                  <div key={attempt} className={attempt > 0 ? 'shake mt-6 space-y-4' : 'mt-6 space-y-4'}>
                    <div>
                      <label htmlFor="email" className="label">Email</label>
                      <input
                        id="email"
                        type="email"
                        autoComplete="email"
                        autoFocus
                        required
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        aria-invalid={Boolean(error)}
                        className="input"
                      />
                    </div>

                    {mode !== 'reset' && (
                      <div>
                        <div className="flex items-baseline justify-between">
                          <label htmlFor="password" className="label">Password</label>
                          {mode === 'signin' && (
                            <button type="button" onClick={() => switchTo('reset')} className="text-[13px] font-medium text-primary hover:underline">
                              Forgot password?
                            </button>
                          )}
                        </div>
                        <div className="relative">
                          <input
                            id="password"
                            type={show ? 'text' : 'password'}
                            autoComplete={mode === 'signup' ? 'new-password' : 'current-password'}
                            required
                            minLength={mode === 'signup' ? 6 : undefined}
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            aria-invalid={Boolean(error)}
                            aria-describedby={mode === 'signup' ? 'password-hint' : undefined}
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
                        {mode === 'signup' && <p id="password-hint" className="hint">At least 6 characters.</p>}
                      </div>
                    )}
                  </div>

                  {error && <p role="alert" className="fade mt-3 text-sm font-medium text-bad">{error}</p>}
                  {notice && <p role="status" className="fade mt-3 text-sm font-medium text-good">{notice}</p>}

                  <Button type="submit" variant="primary" size="lg" loading={loading} disabled={busy} className="mt-5 w-full">
                    {loading ? text.busy : text.button}
                    {!loading && <ArrowRight size={17} aria-hidden="true" />}
                  </Button>
                </form>

                {mode !== 'reset' && (
                  <>
                    <div className="mt-5 flex items-center gap-3 text-[13px] text-muted" aria-hidden="true">
                      <span className="h-px flex-1 bg-line" />or<span className="h-px flex-1 bg-line" />
                    </div>
                    <Button type="button" size="lg" onClick={handleGoogle} disabled={busy} className="mt-5 w-full">
                      {googleLoading ? <Loader2 size={17} className="animate-spin" aria-hidden="true" /> : <GoogleMark />}
                      Continue with Google
                    </Button>
                  </>
                )}

                <p className="mt-5 text-center text-sm text-muted">
                  {mode === 'signin' && (
                    <>New here? <button type="button" onClick={() => switchTo('signup')} className="font-semibold text-primary hover:underline">Create an account</button></>
                  )}
                  {mode === 'signup' && (
                    <>Already have an account? <button type="button" onClick={() => switchTo('signin')} className="font-semibold text-primary hover:underline">Sign in</button></>
                  )}
                  {mode === 'reset' && (
                    <button type="button" onClick={() => switchTo('signin')} className="font-semibold text-primary hover:underline">Back to sign in</button>
                  )}
                </p>
              </>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}
