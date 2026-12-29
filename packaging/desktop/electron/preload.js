// preload.js — 极薄：只向网页暴露只读的运行环境信息（不暴露 Node/文件系统能力）。
'use strict';

const { contextBridge } = require('electron');

contextBridge.exposeInMainWorld('phonectlDesktop', {
  shell: 'electron',
  electron: process.versions.electron || '',
  platform: process.platform || '',
});
