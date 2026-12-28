import { useCallback, useEffect, useState } from 'react';

// Day/night theme persisted in localStorage, defaulting to prefers-color-scheme.
export function useTheme() {
  const [theme, setTheme] = useState(() => {
    const saved = localStorage.getItem('herbie_theme');
    if (saved) return saved;
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('herbie_theme', theme);
  }, [theme]);

  const toggle = useCallback(() => setTheme((t) => (t === 'dark' ? 'light' : 'dark')), []);
  return { theme, toggle };
}
