# Bekleyen pilot işleri

| Madde | Durum | Saha kabulü |
| --- | --- | --- |
| B11 · RADIUS Accounting | Saha kabulü tamamlandı · 2 Aralık 2026 | 2GL13ZU, OFIS-AP üzerindeki `VV_802.1X` ağına makine EAP-TLS ile bağlandı ve VLAN 140 aldı. `Class` ile Access-Accept #162, oturum #29 ve Accounting Start #55 eşleşti. Canlı OFIS-AP, aynı açık oturum için yaklaşık 60 saniye arayla Interim-Update #56 ve #57 gönderdi. İki kayıt da oturuma bağlı ve süre ile trafik sayaçları artıyor. Önceki saha oturumunda Stop da doğrulandı. |
| A03 · Kullanıcı Wi-Fi | Tamamlandı · 2 Aralık 2026 | 2GL13ZU, OFIS-AP üzerindeki `VV_802.1X` ağına ayrı profilden kurulan kullanıcı sertifikasıyla EAP-TLS üzerinden bağlandı. RADIUS Access-Accept #159, doğrulanmış kullanıcı kimliği ve VLAN 140 atamasını kaydetti. Windows WLAN olayları 12012 ve 8001 kullanıcı doğrulamasını ve bağlantıyı doğruladı. VV-Client01’in mevcut kullanıcı sertifikası geçerli ve iptal kuyruğuna alınmadı. |
| B02 / B04 / G01-A04 · Çok uçlu saha | Ek uç bekleniyor · 2 Aralık 2026 | VV-Client01 ve 2GL13ZU çevrimiçi. Bahadır üçüncü cihazı hazırlıyor. Etkin GPO teslimi ayrıca G01/A04 saha kapsamındadır. |
| G06 · SSID değişimi | Saha ön koşulu açık · 2 Aralık 2026 | 2GL13ZU `VV_802.1X` ağındayken OFIS-AP Interim-Update paketlerinde `Called-Station-Id` yalnız BSSID içeriyor. İncelenen paketlerde `NAS-Port-Id` ve `NAS-Identifier` bulunmadı. Canlı Accounting modeli SSID saklamıyor. Kabul için güvenilir SSID kaynağının oturuma bağlanması ve iki SSID arasında geçişin topolojide doğrulanması gerekiyor. |
