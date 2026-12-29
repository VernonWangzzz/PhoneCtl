// icons.js — 内联 SVG 图标（24x24 stroke，currentColor 继承），零外链。
const ICONS = {
  home: '<path d="M3 11.5 12 4l9 7.5"/><path d="M5 10v9h14v-9"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
  keyboard: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
  camera: '<path d="M4 8h3l1.5-2h7L17 8h3v11H4z"/><circle cx="12" cy="13" r="3.5"/>',
  expand: '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>',
  more: '<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>',
  refresh: '<path d="M20 12a8 8 0 1 1-2.3-5.6"/><path d="M20 4v5h-5"/>',
  search: '<circle cx="11" cy="11" r="6"/><path d="M20 20l-4.3-4.3"/>',
  play: '<path d="M7 5l12 7-12 7z"/>',
  edit: '<path d="M4 20h4l10-10-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
  folder: '<path d="M3 7h6l2 2h10v10H3z"/>',
  file: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>',
  upload: '<path d="M12 17V6M7 11l5-5 5 5M4 20h16"/>',
  download: '<path d="M12 4v11M7 10l5 5 5-5M4 20h16"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 13l4 4L19 7"/>',
  alert: '<path d="M12 4l9 16H3z"/><path d="M12 10v5M12 18h.01"/>',
  device: '<rect x="7" y="3" width="10" height="18" rx="2"/><path d="M10 19h4"/>',
  inspect: '<rect x="3" y="4" width="18" height="14" rx="2"/><path d="M7 21h10"/><path d="M8 9h8M8 13h5"/>',
  copy: '<rect x="8" y="8" width="11" height="11" rx="2"/><path d="M5 15V5h10"/>',
  chevron: '<path d="M9 6l6 6-6 6"/>',
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
  // 与 Agent 会话页（third_party/dsh/packages/client/ui-phone-ctl LOGO_SVG）保持同一手机图标
  logo: '<rect x="6.5" y="3" width="11" height="18" rx="2.8" stroke-width="1.7"/><path d="M9.6 8.2h4.8M9.6 11.4h4.8" stroke-width="1.4"/><circle cx="12" cy="17.4" r="1.05" fill="currentColor" stroke="none"/>',
};

export function icon(name, size = 16) {
  const body = ICONS[name] || ICONS.device;
  return `<svg class="ic" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}
