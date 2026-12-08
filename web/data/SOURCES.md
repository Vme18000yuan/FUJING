# 攻击来源地图的数据来源

## IP 国家/地区定位

服务端使用本地的 `dbip-country-lite.mmdb`。文件来自 DB-IP 的 2026 年 12 月 Country Lite 发布包，支持 IPv4 和 IPv6。MMDB 元数据中的构建时间为 2026-12-01 02:37:53 UTC。下载后仅解压，库内容保持原样。[DB-IP 发布页](https://db-ip.com/db/download/ip-to-country-lite) · [该月原始压缩包](https://download.db-ip.com/free/dbip-country-lite-2026-12.mmdb.gz)

数据提供者为 DB-IP，许可为 CC BY 4.0。显示结果的网页应保留指向 DB-IP 的署名链接。离线读取 `country.iso_code` 字段，数据库本身不提供请求来源的城市坐标。首次部署或更新此文件时可按下列 SHA-256 核验。[IP Geolocation by DB-IP](https://db-ip.com) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)

| 文件 | SHA-256 |
|---|---|
| 原始 gzip | `377db6bea7629904eace4bfc84291d1bf9008bc05c71a1b24af2ffa37b10c521` |
| 本地 MMDB | `83d74f5ddede7aa8a842e4025318f5428e06db969593a9210b92c80b17c09c1d` |

本版本离线抽查得到 `8.8.8.8 → US`、`223.5.5.5 → CN`、`1.1.1.1 → AU`、`2001:4860:4860::8888 → CA`。结果取决于数据版本，IP 可能属于代理、共享出口或任播网络。无匹配记录（包括测试文档地址）、无国家字段或无有效锚点时，保留原始事件并在视图中归入未定位。

## 世界边界和代表点

浏览器地图 `public/data/world.geo.json` 使用 Natural Earth 1:110m v5.1.2 的 Admin 0 Countries 数据，坐标采用 WGS84 经度、纬度，保留 D3 球面多边形环方向。处理步骤是移除无关属性、将坐标保留三位小数、去掉量化后退化的一块微小面，并把缺少双字母码的两块面积归入相应地理代码（CYN → CY、SOL → SO）。保留 175 个可绘制要素。代表点采用 Natural Earth 的 `LABEL_X` 与 `LABEL_Y`。Natural Earth 数据属于公共领域。[固定版 GeoJSON](https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_110m_admin_0_countries.geojson) · [使用条款](https://www.naturalearthdata.com/about/terms-of-use/)

`public/data/regions.json` 是以大写国家/地区代码为键的 248 项索引。条目字段为 `name`、`lon`、`lat`。对在这份小比例尺地图中没有独立多边形的 73 个地区，取 IANA tzdb 2025b 的公共领域 `zone.tab` 中首个代表地点作标记，例如香港、澳门和新加坡。保留 Natural Earth 使用的 `XK` 区域码。布韦岛（BV）、赫德岛和麦克唐纳群岛（HM）不在此代表点索引中。所有坐标都是地区级制图锚点。[IANA tzdb 2025b 地点表](https://github.com/eggert/tz/blob/2025b/zone.tab)

中文地区名称采用 Unicode CLDR 47.0.0 的中文地区显示名，适用 Unicode License v3；许可证随静态地图资源分发。[CLDR 中文地区数据](https://github.com/unicode-org/cldr-json/blob/47.0.0/cldr-json/cldr-localenames-full/main/zh/territories.json) · [本地 Unicode 许可](../public/data/UNICODE-LICENSE.txt)

| 文件 | SHA-256 |
|---|---|
| Natural Earth 上游 GeoJSON | `6866c877d39cba9c357620878839b336d569f8c662d3cfab4cb1dbe2d39c977f` |
| tzdb 输入 `zone.tab` | `586b4207e6c76722de82adcda6bf49d761f668517f45a673f64da83b333eecc4` |
| CLDR 中文地区名输入 | `539c540399611f96c574ee3f19c9d6abec7b8ff71c6cb651e4e1c1cd3ed3bed8` |
| 本地 `world.geo.json` | `002b0e2f0e610b7f50be6d903159b1599d1e93dba5931fead1596115f3a8d774` |
| 本地 `regions.json` | `9280cc98a6b0b8e3e6272c24e17e308e610086bc4c93bc4f0853f337df07ffc3` |
