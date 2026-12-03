# Browser-Only OEM Catalog PDFs (Manual Download Instructions)

The three OEM switchboard documents below are served behind vendor Akamai/WAF bot protection (`HTTP 403` to automated non-browser HTTP clients).
Do **not** attempt automated bypasses; download them manually via a standard desktop browser if needed for offline evaluation and save them into `data/oem_catalog/` using the target filenames below.

| Vendor | Document | Official URL | Target Path | HTTP Probe Status |
| :--- | :--- | :--- | :--- | :--- |
| Eaton | Pow-R-Line Xpert Switchboard Design Guide (`DG015001EN`) | https://www.eaton.com/content/dam/eaton/products/design-guides---consultant-audience/eaton-swbd-prlxpert-design-guide-dg015001en.pdf | `data/oem_catalog/Eaton_Pow-R-Line_Xpert_DG015001EN.pdf` | 403 (browser-only) |
| Eaton | Pow-R-Line XD Switchboard Design Guide (`DG015003EN`) | https://www.eaton.com/content/dam/eaton/products/design-guides---consultant-audience/eaton-swbd-prlxd-design-guide-dg015003en.pdf | `data/oem_catalog/Eaton_Pow-R-Line_XD_DG015003EN.pdf` | 403 (browser-only) |
| Schneider Electric | Square D QED-2 Low Voltage Switchboard Catalog (`2700CT1101`) | https://www.se.com/us/en/download/document/2700CT1101/ | `data/oem_catalog/Schneider_QED2_2700CT1101.pdf` | 403 (browser-only) |
