export const THEME_STORAGE_KEY = "pairtab.theme";

export type IconPalette = { from: string; to: string; ink: string };

const DARK_ICON_PALETTES: readonly IconPalette[] = [
  { from: "#2A3550", to: "#1C2438", ink: "#C7D7FA" },
  { from: "#4A2A2E", to: "#321C1F", ink: "#FFC9CC" },
  { from: "#1E4536", to: "#142D25", ink: "#A8F0C8" },
  { from: "#4A3F1C", to: "#2F2812", ink: "#FDE68A" },
  { from: "#2E333D", to: "#1F232B", ink: "#D1D5DB" },
  { from: "#3B2A4A", to: "#281C33", ink: "#E2CCF5" },
];

const LIGHT_ICON_PALETTES: readonly IconPalette[] = [
  { from: "#DBEAFE", to: "#BFDBFE", ink: "#1E3A8A" },
  { from: "#FEE2E2", to: "#FECACA", ink: "#7F1D1D" },
  { from: "#DCFCE7", to: "#BBF7D0", ink: "#14532D" },
  { from: "#FEF3C7", to: "#FDE68A", ink: "#78350F" },
  { from: "#F3F4F6", to: "#E5E7EB", ink: "#1F2937" },
  { from: "#2563EB", to: "#1E40AF", ink: "#FFFFFF" },
];

export const THEME_CATALOG = {
  dark: { label: "Dark", scheme: "dark", iconPalettes: DARK_ICON_PALETTES },
  light: { label: "Light", scheme: "light", iconPalettes: LIGHT_ICON_PALETTES },
} as const;

export type ThemeId = keyof typeof THEME_CATALOG;

export const DEFAULT_THEME: ThemeId = "dark";

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return !!value && Object.prototype.hasOwnProperty.call(THEME_CATALOG, value);
}

export function applyTheme(theme: ThemeId): void {
  document.documentElement.dataset.theme = theme;
  document.documentElement.style.colorScheme = THEME_CATALOG[theme].scheme;
}
