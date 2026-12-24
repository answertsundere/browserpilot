// ReplayPilot Open-Source Edition Runtime Configuration
"use strict";
(typeof self !== "undefined" ? self : window).__RUNTIME_CFG = {
  flywheelEnabled: false,
  flywheelAutoProbe: false,
  flywheelDomains: [],
  // v0.33.0 环境注册（M1）：focus 保持原有前台跟随行为；background 供无人值守多开使用（AI 不置前、不抢焦点）。
  envRegistry: true,
  envMode: "focus",
  stealthDomains: ["taobao.com", "tmall.com", "alipay.com", "alimama.com"],
  inputBackend: "auto",
  edition: "open",
  brandName: "ReplayPilot",
  brandFull: "ReplayPilot — AI Browser Copilot",
  defaultDash: "http://127.0.0.1:18765",
  enableFleet: false,
  aiGroupTitle: "ReplayPilot",
  pageSpecs: ["baidu_search.json"],
  footerText: "ReplayPilot · Open-Source AI Browser Copilot (MIT)",
  accountPlaceholder: {
    label: "e.g. GitHub / Admin Portal",
    domains: "github.com, app.example.com"
  }
};
