// store.js — 单一状态源（普通对象，不引框架）。各模块直接读写并调用渲染函数。
export const store = {
  devices: [],
  devicesLoaded: false,
  selected: new Set(),
  current: null,
  showOffline: localStorage.getItem('phonectl_show_offline') === '1',
  search: '',
  savedGroups: {},
  stateById: {},
  flows: [],
  agents: [],
  schedules: [],
  pumps: {},
  recording: false,
  // 检查器「加入流程」的草稿步骤（没有打开流程编辑器时存这里）
  draftSteps: (() => {
    try { return JSON.parse(localStorage.getItem('phonectl_draft_steps') || '[]'); } catch (e) { return []; }
  })(),
};

export function saveDraftSteps() {
  localStorage.setItem('phonectl_draft_steps', JSON.stringify(store.draftSteps));
}

export function deviceName(d) {
  return (d && (d.alias || d.name || d.id)) || '';
}

export function visibleDevices() {
  const q = store.search.trim().toLowerCase();
  return store.devices.filter((d) => {
    if (!store.showOffline && d.state === 'offline') return false;
    if (!q) return true;
    const hay = [d.id, d.name, d.alias, d.platform, d.state].filter(Boolean).join(' ').toLowerCase();
    return hay.includes(q);
  });
}
