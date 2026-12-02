# Bekleyen pilot işleri

| Madde | Durum | Saha kabulü |
| --- | --- | --- |
| B11 · RADIUS Accounting | Interim-Update açık · 2 Aralık 2026 | 2GL13ZU, OFIS-AP üzerindeki `VV_802.1X` ağına makine EAP-TLS ile bağlandı ve VLAN 140 aldı. `Class` ile Access-Accept #153, oturum #25 ve Accounting Start #47 kesin eşleşti. OFIS-AP Start ve Stop kayıtları gönderdi. `Interim-Update` görülmedi. Bu oturum için canlı RADIUS site yapılandırmasında `Acct-Interim-Interval` yoktu. |
| A03 · Kullanıcı Wi-Fi | Tamamlandı · 2 Aralık 2026 | 2GL13ZU, OFIS-AP üzerindeki `VV_802.1X` ağına ayrı profilden kurulan kullanıcı sertifikasıyla EAP-TLS üzerinden bağlandı. RADIUS Access-Accept #159, doğrulanmış kullanıcı kimliği ve VLAN 140 atamasını kaydetti. Windows WLAN olayları 12012 ve 8001 kullanıcı doğrulamasını ve bağlantıyı doğruladı. VV-Client01’in mevcut kullanıcı sertifikası geçerli ve iptal kuyruğuna alınmadı. |
| B02 / B04 / G01-A04 · Çok uçlu saha | Ek uç bekleniyor · 2 Aralık 2026 | VV-Client01 ve 2GL13ZU çevrimiçi. Bahadır üçüncü cihazı hazırlıyor. Etkin GPO teslimi ayrıca G01/A04 saha kapsamındadır. |
