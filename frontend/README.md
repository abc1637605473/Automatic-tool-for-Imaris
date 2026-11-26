# MOAB2 Studio

本地离线共聚焦 ROI 选区与 Imaris 10.1 批处理统计前端工作台（React + TypeScript + Vite + Tailwind CSS）。

## 常用命令

```bash
npm run dev       # 本地开发（自动代理 /api 与 /previews 至 http://127.0.0.1:8765）
npm run lint      # oxlint 静态检查
npm test          # Node 原生单元测试（ROI 数学与状态元数据）
npm run build     # TypeScript 严格检查 + 生产构建
npm run deploy    # lint -> test -> build -> 同步部署至 ../backend/web/（或 MOAB2_PORTABLE_WEB 指定目录）
```
