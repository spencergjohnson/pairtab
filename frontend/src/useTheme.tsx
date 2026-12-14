import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useState, type ReactNode } from "react";
import { DEFAULT_THEME, THEME_STORAGE_KEY, applyTheme, isThemeId, type ThemeId } from "./themes";


export type ThemePreference = ThemeId | "system";

export const THEME_PREFERENCES: { id: ThemePreference; label: string }[] = [
  { id: "dark", label: "Dark" },
  { id: "light", label: "Light" },
  { id: "system", label: "System" },
];

const DARK_QUERY = "(prefers-color-scheme: dark)";

const systemTheme = (): ThemeId => (window.matchMedia(DARK_QUERY).matches ? "dark" : "light");

const resolveTheme = (pref: ThemePreference): ThemeId => (pref === "system" ? systemTheme() : pref);

function readStoredPreference(): ThemePreference {
  try {
    const raw = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (raw === "system" || isThemeId(raw)) return raw;
  } catch {

  }
  return DEFAULT_THEME;
}

type ThemeValue = {

  theme: ThemeId;

  preference: ThemePreference;
  setTheme: (next: ThemePreference) => void;
};

const ThemeContext = createContext<ThemeValue | null>(null);

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [preference, setPreference] = useState(readStoredPreference);
  const [theme, setResolved] = useState<ThemeId>(() => resolveTheme(preference));
  const setTheme = useCallback((next: ThemePreference) => {
    setPreference(next);
    setResolved(resolveTheme(next));
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {

    }
  }, []);
  useEffect(() => {
    if (preference !== "system") return;
    const mq = window.matchMedia(DARK_QUERY);
    const onChange = () => setResolved(systemTheme());
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
  }, [preference]);
  useLayoutEffect(() => {
    applyTheme(theme);
  }, [theme]);
  const value = useMemo(() => ({ theme, preference, setTheme }), [theme, preference, setTheme]);
  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeValue {
  return useContext(ThemeContext) ?? { theme: DEFAULT_THEME, preference: DEFAULT_THEME, setTheme: () => {} };
}
