"""Settings labels of the panel in the eleven UI languages besides zh and en.

zh and en stay next to the fields in ``settings.py``. Every other language is one row of
:data:`TEXTS` here, in the order of :data:`IDS`. ``settings.py`` merges them into ``SCHEMA``.
A test keeps the ids, the numbers and the language list in step with the fields. Own translations.
"""
from __future__ import annotations

IDS = (
    "xiaomihub_enabled", "xiaomihub_enabled.help", "central_enabled",
    "central_enabled.help", "gateway_root_enabled", "gateway_root_enabled.help",
    "xiaomihub_host", "xiaomihub_host.help", "xiaomihub_port",
    "xiaomihub_port.help", "aqara_enabled", "aqara_enabled.help",
    "aqara_hosts", "aqara_hosts.help", "aqara_lan_password",
    "aqara_lan_password.help", "miio_lan_enabled", "cloud_mqtt_enabled",
    "cloud_http_enabled", "poll_interval", "poll_interval.help",
    "poll_only_if_no_local", "poll_only_if_no_local.help", "cloud_region",
    "ble_local_radio", "ble_local_radio.help", "router_attempt_timeout",
    "router_attempt_timeout.help", "router_prefer_push_reads", "router_prefer_push_reads.help",
    "router_hedge_reads", "router_hedge_reads.help", "router_hedge_to_cloud",
    "router_hedge_to_cloud.help", "router_breaker_failures", "router_breaker_failures.help",
    "router_breaker_cooldown", "router_breaker_cooldown.help", "hide_non_standard",
    "hide_non_standard.help", "log_level", "ai_enabled",
    "ai_enabled.help", "ai_base_url", "ai_base_url.help",
    "ai_api_key", "ai_api_key.help", "ai_model",
    "ai_model.help", "ai_actions_enabled", "ai_actions_enabled.help",
    "ai_steward", "ai_steward.help", "ai_steward_interval",
    "ai_steward_interval.help", "section.hubs", "section.paths",
    "section.cloud", "section.ble", "section.routing",
    "section.entities", "section.general", "section.ai",
    "opt.auto", "opt.on", "opt.off",
    "section.zhonghong", "zhonghong_enabled", "zhonghong_enabled.help",
    "zhonghong_transport", "zhonghong_transport.help", "zhonghong_host",
    "zhonghong_host.help", "zhonghong_port", "zhonghong_port.help",
    "zhonghong_gateway_addr", "zhonghong_gateway_addr.help", "opt.udp",
    "opt.tcp",
    "section.panel", "hide_energy_tab", "hide_energy_tab.help",
    "hide_ecosystems_tab", "hide_ecosystems_tab.help",
    "hide_migrate_tab", "hide_migrate_tab.help",
    "hide_ai_tab", "hide_ai_tab.help",
    "ai_protocol", "ai_protocol.help",
    "ai_temperature", "ai_temperature.help",
    "ai_max_tokens", "ai_max_tokens.help",
    "ai_history_turns", "ai_history_turns.help",
    "ai_strip_emoji", "ai_strip_emoji.help",
    "auto_enable_switch_flex_mode", "auto_enable_switch_flex_mode.help",
    "auto_assign_ble_mesh_room", "auto_assign_ble_mesh_room.help",
    "ble_auto_discover_join", "ble_auto_discover_join.help",
    "ble_mesh_reset_self_heal", "ble_mesh_reset_self_heal.help",
)

_BLOBS: dict[str, str] = {
    'de': """\
xiaomihub lokaler Hub
Automatisch: an, wenn gefunden
Xiaomi-Zentralhub
Automatisch: an, wenn gefunden
Gerootete Gateways
Automatisch: an, wenn gefunden
xiaomihub-Host
Leer = automatisch suchen
xiaomihub-MQTT-Port
0 = Standard
Aqara-Hubs
Automatisch: an, wenn ein Hub gefunden oder eingetragen wurde
Aqara-Hub-Adressen
Zusätzliche Hubs neben den gefundenen, durch Komma getrennt
Aqara-LAN-Schlüssel
Das LAN-Protokoll-Passwort aus der App; leer = nur lesen
miio über LAN
Cloud-Push
Cloud-Anfragen (Ersatzweg)
Abfrageintervall (s)
Nur Geräte ohne Push; 0 = aus
Nur abfragen, wenn kein lokaler Pfad besteht
Lokal erreichbare Geräte nicht mehr zeitgesteuert abfragen; nur reine Cloud-Geräte ohne Push abfragen
Cloud-Region
Bluetooth dieses Hosts verwenden
Mit dem Bluetooth-Adapter des Home-Assistant-Hosts scannen
Anfrage-Timeout (s)
Längste Wartezeit auf einem Pfad, bevor der nächste drankommt
Von Push-Pfaden lesen
Ein Pfad, der gerade gepusht hat, kennt den aktuellen Zustand; Lesen verursacht keinen Gerätedatenverkehr
Langsame Lesezugriffe absichern
Ist der erste Pfad langsamer als üblich, wird zusätzlich der nächste gefragt; die erste Antwort gewinnt
Absicherung auch über die Cloud
Verbraucht Cloud-Anfragekontingent
Fehler, bevor ein Pfad pausiert
Während der Pause werden sofort andere Pfade genutzt
Pfadpause (s)
Danach eine Testanfrage; bei Erfolg läuft der Pfad wieder
Nicht standardkonforme Entitäten ausblenden
Herstellerspezifische Eigenschaften starten deaktiviert; bei Bedarf in HA aktivieren
Log-Stufe
KI-Steuerung einschalten
KI-Anfragen senden Namen und Zustände der für die KI erlaubten Geräte an den eingestellten KI-Dienst.
Adresse des KI-Dienstes
OpenAI-kompatible API; leer = nur auf diesem Computer suchen (127.0.0.1:8092, :11434, :1234)
Schlüssel des KI-Dienstes
Optional; für einen lokalen Dienst ohne Schlüssel leer lassen
KI-Modell
Aus der Modellliste des Dienstes wählen; leer = das erste
KI-Aktionen ausführen lassen
Aus = KI, Regeln und der Verwalter steuern nichts
KI-Verwalter
Die KI sucht gelegentlich sichere Aktionen an den erlaubten Geräten und führt sie aus; alles wird protokolliert
Intervall des KI-Verwalters (s)
Mindestens 300 s
Lokale Hubs
Verbindungspfade
Xiaomi-Cloud
Bluetooth
Routing
Entitäten
Allgemein
KI-Steuerung
Automatisch
An
Aus
ZhongHong Klima-Gateway
ZhongHong-Gateway verwenden
Aktiv, sobald eine Adresse gesetzt ist; das LAN wird nie gescannt
Verbindungsart
UDP 43708 (<1 ms) bei B17 und lokalen Firmwares verwenden
Gateway-Adresse
Gateway-IP eintragen; leer = aus
Gateway-Port
0 = Protokollstandard (UDP 43708 / TCP 9999)
Gateway-Nummer
Gateway-Adresse (0 bei B17; bei UDP automatisch erkannt)
UDP direkt (43708, empfohlen)
TCP dauerhaft (9999)
Panel-Navigation
Tab „Energie“ ausblenden
Energie-Tab ausblenden, wenn nicht benötigt (ohne Konfiguration kein Hintergrundaufwand)
Tab „Ökosysteme“ ausblenden
Multi-Ökosystem-Tab für eine reine Mi-Home-Ansicht ausblenden
Tab „Migration“ ausblenden
Migrationsassistent-Tab nach dem Wechsel ausblenden
Tab „KI“ ausblenden
KI-Steuerungs-Tab ausblenden, wenn nicht genutzt
KI-Protokoll
auto erkennt OpenAI, Anthropic oder Ollama anhand der Adresse
Sampling-Temperatur
Steuert die Zufälligkeit (0 bis 2; 0 für stabile Antworten)
Maximale Ausgabe-Tokens
0 = unbegrenzt; maximal 32768
Gesprächsverlauf (Runden)
Gespeicherte Runden für Assist (0 = aus, maximal 20)
Emojis aus Antworten entfernen
Entfernt Emojis vor der Rückgabe oder Sprachausgabe
Flex-Modus bei Schaltern automatisch aktivieren
Aktiviert den Flex-Schaltermodus automatisch für alle unterstützten Aktoren und Wandschalter, einschließlich neuer Geräte
Nächsten Raum für neue BLE-/Mesh-Geräte automatisch zuweisen
Weist nicht zugeordneten neuen Bluetooth- und Mesh-Geräten automatisch den nächsten Xiaomi-Konto- und Home-Assistant-Raum anhand von Proxy-, Gateway- und Nachbargerätesignalen zu
Neue BLE-/Mesh-Geräte automatisch erkennen und hinzufügen
Synchronisiert bei neuen Bluetooth- oder Mesh-Signalen automatisch neu gekoppelte Xiaomi-Geräte samt Schlüsseln, bindet unverschlüsselte Sensoren direkt ein und registriert sie im System
Zurückgesetzte BLE-Mesh-Schalter automatisch wiederherstellen
Erkennt versehentlich per Schaltfolge zurückgesetzte bekannte BLE-Mesh-Schalter, bindet sie über das nächste Xiaomi-Gateway neu ein und stellt Name, Raum und Flex-Modus wieder her.""",
    'es': """\
Hub local xiaomihub
Automático: activado si se encuentra
Concentrador central Xiaomi
Automático: activado si se encuentra
Pasarelas con root
Automático: activado si se encuentra
Host de xiaomihub
Vacío = buscarlo automáticamente
Puerto MQTT de xiaomihub
0 = predeterminado
Hubs Aqara
Automático: activado si se encuentra o se introduce un hub
Direcciones de hubs Aqara
Hubs que añadir además de los encontrados, separados por comas
Clave LAN de Aqara
La contraseña del protocolo LAN que figura en la app; vacío = solo lectura
miio por LAN
Notificaciones de la nube
Peticiones a la nube (respaldo)
Intervalo de sondeo (s)
Solo dispositivos sin notificaciones; 0 = desactivado
Sondear solo si no hay ruta local
No sondear periódicamente los dispositivos alcanzables en local; sondear solo los de nube sin notificaciones
Región de la nube
Usar el Bluetooth de este host
Escanear con el adaptador Bluetooth del host de Home Assistant
Tiempo de espera por petición (s)
Espera máxima en una ruta antes de pasar a la siguiente
Leer de las rutas con notificaciones
Una ruta que acaba de notificar tiene el estado actual; leerla no genera tráfico hacia el dispositivo
Cubrir lecturas lentas
Si la primera ruta va más lenta de lo habitual, se consulta también la siguiente; gana la primera respuesta
Cubrir también con la nube
Consume cuota de peticiones a la nube
Fallos antes de pausar una ruta
Durante la pausa se usan otras rutas de inmediato
Pausa de la ruta (s)
Después se hace una petición de prueba; si funciona, la ruta se reanuda
Ocultar entidades no estándar
Las propiedades propias del fabricante empiezan desactivadas; actívalas en HA si hace falta
Nivel de registro
Activar el control por IA
Las solicitudes de IA envían los nombres y estados de los dispositivos permitidos al servicio de IA configurado.
Dirección del servicio de IA
API compatible con OpenAI; vacío = buscar solo en este equipo (127.0.0.1:8092, :11434, :1234)
Clave del servicio de IA
Opcional; déjala vacía para un servicio local sin clave
Modelo de IA
Elige de la lista de modelos del servicio; vacío = el primero
Permitir que la IA ejecute acciones
Desactivado = la IA, las reglas y el asistente no controlan nada
Asistente de IA
De vez en cuando la IA busca acciones seguras en los dispositivos permitidos y las ejecuta; todo queda registrado
Intervalo del asistente de IA (s)
Mínimo 300 s
Concentradores locales
Rutas de conexión
Nube de Xiaomi
Bluetooth
Enrutamiento
Entidades
General
Control por IA
Automático
Activado
Desactivado
Pasarela de aire ZhongHong
Usar la pasarela ZhongHong
Se activa al indicar una direccion; nunca se escanea la red local
Transporte
Usa UDP 43708 (<1 ms) en B17 y firmwares locales
Direccion de la pasarela
Escribe la IP de la pasarela; vacio = desactivado
Puerto de la pasarela
0 = predeterminado del protocolo (UDP 43708 / TCP 9999)
Numero de pasarela
Direccion de la pasarela (0 en B17; autodetectada en UDP)
UDP directo (43708, recomendado)
TCP persistente (9999)
Navegación del panel
Ocultar pestaña Energía
Ocultar la pestaña Energía cuando no se use (cero consumo en segundo plano si no está configurada)
Ocultar pestaña Ecosistemas
Ocultar la pestaña multi-ecosistema para una vista solo de Mi Home
Ocultar pestaña Migrar
Ocultar la pestaña del asistente de migración al terminar
Ocultar pestaña IA
Ocultar la pestaña de control IA cuando no se use
Protocolo de IA
auto elige OpenAI, Anthropic u Ollama según la dirección
Temperatura de muestreo
Controla la aleatoriedad (0 a 2; 0 para respuestas estables)
Máximo de tokens de salida
0 = sin límite; hasta 32768
Turnos de memoria
Turnos recientes guardados en Assist (0 = desactivado, máx. 20)
Quitar emojis de las respuestas
Elimina símbolos emoji antes de responder o hablar
Activar modo flex automático en interruptores
Activa automáticamente el modo flex en todos los interruptores y módulos compatibles, incluidos los dispositivos nuevos
Asignar habitación más cercana a nuevos dispositivos BLE/Mesh
Asigna automáticamente dispositivos Bluetooth y Mesh nuevos sin habitación a la habitación más cercana de la cuenta Xiaomi y Home Assistant según la señal del proxy, puerta de enlace y dispositivos cercanos
Descubrir y añadir automáticamente nuevos dispositivos BLE/Mesh
Al detectar nuevos anuncios Bluetooth o Mesh cercanos, sincroniza automáticamente los dispositivos y claves recién emparejados en la cuenta Xiaomi, integra sensores sin cifrar y los registra en el hogar
Autocuración de interruptores BLE Mesh restablecidos
Detecta interruptores y relés BLE Mesh conocidos restablecidos por pulsación continua, los revincula mediante la puerta de enlace Xiaomi más cercana y restaura nombre, habitación y modo flex.""",
    'fr': """\
Hub local xiaomihub
Automatique : actif si trouvé
Hub central Xiaomi
Automatique : actif si trouvé
Passerelles rootées
Automatique : actif si trouvé
Hôte xiaomihub
Vide = recherche automatique
Port MQTT de xiaomihub
0 = par défaut
Hubs Aqara
Automatique : actif si un hub est trouvé ou saisi
Adresses des hubs Aqara
Hubs à ajouter en plus de ceux trouvés, séparés par des virgules
Clé LAN Aqara
Le mot de passe du protocole LAN indiqué dans l'app ; vide = lecture seule
miio en LAN
Push du cloud
Requêtes au cloud (secours)
Intervalle d'interrogation (s)
Uniquement les appareils sans push ; 0 = désactivé
Interroger seulement sans chemin local
Ne plus interroger périodiquement les appareils joignables en local ; interroger seulement ceux du cloud sans push
Région du cloud
Utiliser le Bluetooth de cet hôte
Scanner avec l'adaptateur Bluetooth de l'hôte Home Assistant
Délai d'attente par requête (s)
Attente maximale sur un chemin avant de passer au suivant
Lire depuis les chemins qui envoient du push
Un chemin qui vient d'envoyer un état a des données à jour ; le lire ne génère aucun trafic vers l'appareil
Doubler les lectures lentes
Si le premier chemin est plus lent que d'habitude, interroger aussi le suivant ; la première réponse l'emporte
Doubler aussi vers le cloud
Consomme le quota de requêtes du cloud
Échecs avant la pause d'un chemin
Pendant la pause, les autres chemins sont utilisés aussitôt
Pause du chemin (s)
Ensuite une requête d'essai ; si elle réussit, le chemin reprend
Masquer les entités non standard
Les propriétés propres au fabricant sont désactivées au départ ; activez-les dans HA si besoin
Niveau de journal
Activer le contrôle par IA
Les requêtes IA envoient les noms et états des appareils autorisés au service d'IA configuré.
Adresse du service d'IA
API compatible OpenAI ; vide = chercher uniquement sur cet ordinateur (127.0.0.1:8092, :11434, :1234)
Clé du service d'IA
Facultatif ; laissez vide pour un service local sans clé
Modèle d'IA
À choisir dans la liste des modèles du service ; vide = le premier
Laisser l'IA exécuter des actions
Désactivé = l'IA, les règles et l'intendant ne contrôlent rien
Intendant IA
De temps en temps, l'IA cherche des actions sûres sur les appareils autorisés et les exécute ; tout est journalisé
Intervalle de l'intendant IA (s)
Au moins 300 s
Hubs locaux
Chemins de connexion
Cloud Xiaomi
Bluetooth
Routage
Entités
Général
Contrôle par IA
Automatique
Activé
Désactivé
Passerelle clim ZhongHong
Utiliser la passerelle ZhongHong
Actif des qu'une adresse est indiquee ; le reseau local n'est jamais scanne
Mode de liaison
Utiliser UDP 43708 (<1 ms) sur B17 et firmwares locaux
Adresse de la passerelle
Saisir l'IP de la passerelle ; vide = desactive
Port de la passerelle
0 = valeur par defaut du protocole (UDP 43708 / TCP 9999)
Numero de passerelle
Adresse de la passerelle (0 sur B17 ; detectee auto en UDP)
UDP direct (43708, recommande)
TCP persistant (9999)
Navigation du panneau
Masquer l'onglet Énergie
Masquer l'onglet Énergie s'il n'est pas utilisé (zéro charge en arrière-plan sans configuration)
Masquer l'onglet Écosystèmes
Masquer l'onglet multi-écosystèmes pour une vue purement Mi Home
Masquer l'onglet Migration
Masquer l'onglet d'assistant de migration une fois terminé
Masquer l'onglet IA
Masquer l'onglet de contrôle IA s'il n'est pas utilisé
Protocole IA
auto choisit OpenAI, Anthropic ou Ollama selon l'adresse
Température d'échantillonnage
Contrôle la variabilité (0 à 2 ; 0 pour des réponses stables)
Jetons de sortie max.
0 = illimité ; jusqu'à 32768
Tours d'historique
Tours récents gardés pour Assist (0 = désactivé, max 20)
Retirer les émojis des réponses
Supprime les émojis avant de répondre ou de lire à voix haute
Activer automatiquement le mode flex sur les interrupteurs
Active automatiquement le mode interrupteur flex sur tous les micromodules et interrupteurs muraux compatibles, y compris les nouveaux appareils
Attribuer automatiquement la pièce la plus proche aux nouveaux appareils BLE/Mesh
Attribue automatiquement aux nouveaux appareils Bluetooth et Mesh sans pièce la pièce Xiaomi et Home Assistant la plus proche selon le signal du proxy, de la passerelle et des appareils voisins
Détecter et ajouter automatiquement les nouveaux appareils BLE/Mesh
Lorsqu'une nouvelle diffusion Bluetooth ou Mesh est détectée, synchronise automatiquement les appareils et clés Xiaomi nouvellement associés, intègre les capteurs non chiffrés et les ajoute à la maison
Auto-réparation des interrupteurs BLE Mesh réinitialisés
Détecte les interrupteurs et relais BLE Mesh connus réinitialisés par appuis répétés, les réassocie via la passerelle Xiaomi la plus proche et restaure nom, pièce et mode flex.""",
    'it': """\
Hub locale xiaomihub
Automatico: attivo se trovato
Hub centrale Xiaomi
Automatico: attivo se trovato
Gateway con root
Automatico: attivo se trovato
Host xiaomihub
Vuoto = cerca automaticamente
Porta MQTT di xiaomihub
0 = predefinita
Hub Aqara
Automatico: attivo se un hub viene trovato o inserito
Indirizzi degli hub Aqara
Hub da aggiungere oltre a quelli trovati, separati da virgole
Chiave LAN Aqara
La password del protocollo LAN che si trova nell'app; vuoto = sola lettura
miio via LAN
Push dal cloud
Richieste al cloud (riserva)
Intervallo di polling (s)
Solo dispositivi senza push; 0 = disattivato
Polling solo senza percorso locale
Niente polling programmato per i dispositivi raggiungibili in locale; solo per quelli solo cloud senza push
Regione del cloud
Usa il Bluetooth di questo host
Scansiona con l'adattatore Bluetooth dell'host di Home Assistant
Timeout della richiesta (s)
Attesa massima su un percorso prima di passare al successivo
Leggi dai percorsi con push
Un percorso che ha appena inviato un push ha lo stato aggiornato; leggerlo non genera traffico verso il dispositivo
Copri le letture lente
Se il primo percorso è più lento del solito, interroga anche il successivo; vince la prima risposta
Copri anche con il cloud
Consuma la quota di richieste al cloud
Errori prima della pausa di un percorso
Durante la pausa si usano subito gli altri percorsi
Pausa del percorso (s)
Poi una richiesta di prova; se riesce, il percorso riprende
Nascondi le entità non standard
Le proprietà specifiche del produttore partono disattivate; attivale in HA se serve
Livello del registro
Attiva il controllo IA
Le richieste IA inviano nomi e stati dei dispositivi consentiti al servizio IA configurato.
Indirizzo del servizio IA
API compatibile con OpenAI; vuoto = cerca solo su questo computer (127.0.0.1:8092, :11434, :1234)
Chiave del servizio IA
Facoltativa; lasciala vuota per un servizio locale senza chiave
Modello IA
Scegli dall'elenco dei modelli del servizio; vuoto = il primo
Consenti all'IA di eseguire azioni
Disattivato = IA, regole e assistente non controllano nulla
Assistente IA
Ogni tanto l'IA cerca azioni sicure sui dispositivi consentiti e le esegue; tutto viene registrato
Intervallo dell'assistente IA (s)
Almeno 300 s
Hub locali
Percorsi di connessione
Cloud Xiaomi
Bluetooth
Instradamento
Entità
Generale
Controllo IA
Automatico
Attivo
Disattivato
Gateway clima ZhongHong
Usa il gateway ZhongHong
Attivo quando e impostato un indirizzo; la rete locale non viene mai scansionata
Trasporto
Usa UDP 43708 (<1 ms) su B17 e firmware locali
Indirizzo del gateway
Inserisci l'IP del gateway; vuoto = disattivato
Porta del gateway
0 = predefinito del protocollo (UDP 43708 / TCP 9999)
Numero del gateway
Indirizzo del gateway (0 su B17; rilevato auto in UDP)
UDP diretto (43708, consigliato)
TCP persistente (9999)
Navigazione pannello
Nascondi scheda Energia
Nascondi la scheda Energia quando non serve (zero carico in background se non configurata)
Nascondi scheda Ecosistemi
Nascondi la scheda multi-ecosistema per una vista solo Mi Home
Nascondi scheda Migrazione
Nascondi l'assistente di migrazione a passaggio completato
Nascondi scheda IA
Nascondi la scheda di controllo IA quando non usata
Protocollo IA
auto sceglie OpenAI, Anthropic o Ollama dall'indirizzo
Temperatura di campionamento
Regola la variabilità (0 a 2; 0 per risposte stabili)
Token massimi in uscita
0 = nessun limite; fino a 32768
Turni di cronologia
Turni recenti mantenuti per Assist (0 = spento, max 20)
Rimuovi emoji dalle risposte
Elimina gli emoji prima di restituire la risposta o leggerla
Attiva automaticamente la modalità flex sugli interruttori
Abilita automaticamente la modalità flex su tutti gli interruttori e relè compatibili, inclusi i nuovi dispositivi
Assegna automaticamente la stanza più vicina ai nuovi dispositivi BLE/Mesh
Assegna automaticamente ai nuovi dispositivi Bluetooth e Mesh senza stanza la stanza Xiaomi e Home Assistant più vicina in base al segnale di proxy, gateway e dispositivi vicini
Rileva e aggiungi automaticamente nuovi dispositivi BLE/Mesh
Quando vengono rilevati nuovi annunci Bluetooth o Mesh nelle vicinanze, sincronizza automaticamente i dispositivi e le chiavi dell'account Xiaomi appena associati, adotta i sensori non crittografati e li registra nella casa
Autoriparazione interruttori BLE Mesh ripristinati
Rileva interruttori e relè BLE Mesh noti ripristinati per errore, li riassocia tramite il gateway Xiaomi più vicino e ripristina nome, stanza e modalità flex.""",
    'ja': """\
xiaomihub ローカルハブ
自動: 見つかればオン
Xiaomi セントラルハブ
自動: 見つかればオン
root 済みゲートウェイ
自動: 見つかればオン
xiaomihub のホスト
空欄 = 自動で検索
xiaomihub の MQTT ポート
0 = 既定
Aqara ハブ
自動: ハブが見つかった、または入力されていればオン
Aqara ハブのアドレス
自動検出されたもの以外に追加するハブ(カンマ区切り)
Aqara LAN キー
アプリにある LAN プロトコルのパスワード。空欄 = 読み取りのみ
LAN 経由の miio
クラウドプッシュ
クラウドへのリクエスト(予備)
ポーリング間隔(秒)
プッシュのないデバイスのみ。0 = オフ
ローカル経路がないときだけポーリング
ローカルで到達できるデバイスは定期ポーリングしない。プッシュのないクラウド専用デバイスのみポーリング
クラウドのリージョン
このホストの Bluetooth を使う
Home Assistant ホストの Bluetooth アダプターでスキャンする
リクエストのタイムアウト(秒)
次の経路へ切り替えるまでに、ひとつの経路で待つ最長時間
プッシュのある経路から読む
直前にプッシュした経路は最新の状態を持っており、読み取ってもデバイスへの通信は発生しない
遅い読み取りを並行して補う
最初の経路がいつもより遅いときは次の経路にも同時に問い合わせ、先に返った方を使う
クラウドも並行読み取りに使う
クラウドのリクエスト枠を消費する
経路を停止するまでの失敗回数
停止中はすぐ他の経路を使う
経路の停止時間(秒)
その後一度だけ試し、成功すれば再開する
非標準のエンティティを隠す
メーカー独自のプロパティは無効の状態で始まる。必要なら HA で有効にする
ログレベル
AI コントロールをオンにする
AI へのリクエストには、AI に許可したデバイスの名前と状態が含まれ、設定した AI サービスへ送信されます。
AI サービスのアドレス
OpenAI 互換 API。空欄 = このコンピューターだけを検索(127.0.0.1:8092、:11434、:1234)
AI サービスのキー
任意。キー不要のローカルサービスなら空欄のまま
AI モデル
サービスのモデル一覧から選ぶ。空欄 = 先頭のもの
AI の操作を許可する
オフ = AI、ルール、執事は何も操作しない
AI 執事
ときどき AI が許可されたデバイスで安全な操作を探して実行する。すべて監査に記録される
AI 執事の間隔(秒)
300 秒以上
ローカルハブ
接続経路
Xiaomi クラウド
Bluetooth
ルーティング
エンティティ
一般
AI コントロール
自動
オン
オフ
ZhongHong エアコンゲートウェイ
ZhongHong ゲートウェイを使う
アドレスを設定すると有効。LAN はスキャンしません
通信方式
B17 などローカル機では UDP 43708 (<1 ms) を使用
ゲートウェイのアドレス
ゲートウェイの IP を入力。空欄 = オフ
ゲートウェイのポート
0 = プロトコル既定 (UDP 43708 / TCP 9999)
ゲートウェイ番号
ゲートウェイアドレス (B17 は 0; UDP は自動検出)
UDP 直結 (43708, 推奨)
TCP 常時接続 (9999)
パネルナビゲーション
「エネルギー」タブを非表示
電力パネルを使わない場合は非表示にできます（未設定時はバックグラウンド負荷ゼロ）
「エコシステム」タブを非表示
Mi Home デバイスのみ管理する場合にマルチエコシステムタブを非表示
「移行」タブを非表示
移行完了後に移行アシスタントタブを非表示
「AI」タブを非表示
AI 制御を使わない場合に非表示
AI プロトコル
auto はアドレスから OpenAI / Anthropic / Ollama を自動判別します
サンプリング温度
応答のランダム性を調整します（0 から 2、0 で安定した出力）
最大出力トークン数
0 = 無制限、上限 32768
会話履歴のターン数
Assist で保持する直近ターン数（0 = オフ、最大 20）
応答から絵文字を除去
回答返却や音声読み上げの前に絵文字を取り除きます
スイッチのフレックスモードを自動有効化
対応するすべてのリレー・壁スイッチを自動でフレックス/凌動モードに設定し、新規追加デバイスにも適用します
新規 BLE/Mesh デバイスを最寄りの部屋に自動割り当て
最も強い Bluetooth プロキシ、ゲートウェイ、周辺デバイスの信号強度をもとに、未割り当ての新規 BLE/Mesh デバイスを最寄りの Xiaomi アカウントと Home Assistant の部屋に自動設定します
新しい BLE/Mesh デバイスを自動検出して参加
周辺で新しい Bluetooth または Mesh ブロードキャストを検出すると、新しくペアリングされた Xiaomi アカウントのデバイスと鍵を自動同期し、暗号化されていないセンサーも自動で家庭に登録します
リセットされた BLE Mesh スイッチを自動修復
連続操作などで初期化された既知の BLE Mesh スイッチ・リレーを検知し、最寄りの Xiaomi ゲートウェイ経由で自動再ペアリングして名前・部屋・フレックスモードを復元します。""",
    'nl': """\
xiaomihub lokale hub
Automatisch: aan als gevonden
Xiaomi centrale hub
Automatisch: aan als gevonden
Geroote gateways
Automatisch: aan als gevonden
xiaomihub-host
Leeg = automatisch zoeken
xiaomihub MQTT-poort
0 = standaard
Aqara-hubs
Automatisch: aan als een hub is gevonden of ingevuld
Aqara-hubadressen
Hubs om toe te voegen naast de gevonden hubs, gescheiden door komma's
Aqara LAN-sleutel
Het wachtwoord van het LAN-protocol uit de app; leeg = alleen lezen
miio via LAN
Cloud-push
Cloudverzoeken (terugval)
Pollinginterval (s)
Alleen apparaten zonder push; 0 = uit
Alleen pollen zonder lokaal pad
Lokaal bereikbare apparaten niet meer volgens schema pollen; alleen cloud-apparaten zonder push pollen
Cloudregio
Bluetooth van deze host gebruiken
Scannen met de Bluetooth-adapter van de Home Assistant-host
Time-out per verzoek (s)
Langste wachttijd op één pad voordat het volgende wordt gebruikt
Lezen van paden met push
Een pad dat net heeft gepusht heeft de actuele status; lezen veroorzaakt geen verkeer naar het apparaat
Trage leesacties afdekken
Is het eerste pad trager dan normaal, dan wordt ook het volgende gevraagd; het eerste antwoord wint
Ook via de cloud afdekken
Gebruikt cloudverzoekquotum
Fouten voordat een pad pauzeert
Tijdens de pauze worden meteen andere paden gebruikt
Padpauze (s)
Daarna één proefverzoek; bij succes gaat het pad weer door
Niet-standaard entiteiten verbergen
Fabrikantspecifieke eigenschappen starten uitgeschakeld; schakel ze zo nodig in HA in
Logniveau
AI-bediening aanzetten
AI-verzoeken sturen de namen en standen van de toegestane apparaten naar de ingestelde AI-dienst.
Adres van de AI-dienst
OpenAI-compatibele API; leeg = alleen op deze computer zoeken (127.0.0.1:8092, :11434, :1234)
Sleutel van de AI-dienst
Optioneel; laat leeg voor een lokale dienst zonder sleutel
AI-model
Kies uit de modellijst van de dienst; leeg = de eerste
AI acties laten uitvoeren
Uit = AI, regels en de huismeester bedienen niets
AI-huismeester
Af en toe zoekt de AI veilige acties op de toegestane apparaten en voert ze uit; alles wordt vastgelegd
Interval van de AI-huismeester (s)
Minimaal 300 s
Lokale hubs
Verbindingspaden
Xiaomi-cloud
Bluetooth
Routering
Entiteiten
Algemeen
AI-bediening
Automatisch
Aan
Uit
ZhongHong airco-gateway
ZhongHong-gateway gebruiken
Werkt zodra een adres is ingesteld; het lokale netwerk wordt nooit gescand
Verbinding
Gebruik UDP 43708 (<1 ms) op B17 en lokale firmware
Gateway-adres
IP van de gateway invullen; leeg = uit
Gateway-poort
0 = protocolstandaard (UDP 43708 / TCP 9999)
Gateway-nummer
Gateway-adres (0 op B17; autom. gedetecteerd op UDP)
UDP direct (43708, aanbevolen)
TCP blijvend (9999)
Paneelnavigatie
Tabblad Energie verbergen
Verberg het tabblad Energie als het niet wordt gebruikt (geen achtergrondbelasting zonder configuratie)
Tabblad Ecosystemen verbergen
Verberg het multi-ecosysteemtabblad voor een pure Mi Home-weergave
Tabblad Migratie verbergen
Verberg het tabblad Migratie-assistent na afronding
Tabblad AI verbergen
Verberg het AI-bedieningstabblad als het niet wordt gebruikt
AI-protocol
auto kiest OpenAI, Anthropic of Ollama op basis van het adres
Sampling-temperatuur
Regelt de willekeurigheid (0 tot 2; 0 voor vaste antwoorden)
Max. uitvoertokens
0 = onbeperkt; tot 32768
Gespreksbeurten onthouden
Recente beurten bewaard voor Assist (0 = uit, max. 20)
Emoji's uit antwoorden verwijderen
Verwijdert emoji's vóór antwoorden of voorlezen
Flex-modus automatisch inschakelen op schakelaars
Schakelt automatisch de flex-schakelmodus in op alle ondersteunde relais- en wandschakelaars, inclusief nieuwe apparaten
Nieuwe BLE/Mesh-apparaten automatisch aan dichtstbijzijnde kamer toewijzen
Wijst nieuwe Bluetooth- en Mesh-apparaten zonder kamer automatisch toe aan de dichtstbijzijnde Xiaomi-account- en Home Assistant-kamer op basis van proxy-, gateway- en nabije apparaatsignalen
Nieuwe BLE/Mesh-apparaten automatisch ontdekken en toevoegen
Synchroniseert bij nieuwe Bluetooth- of Mesh-uitzendingen automatisch nieuw gekoppelde Xiaomi-apparaten en sleutels, voegt onversleutelde sensoren toe en registreert ze in huis
Geresette BLE Mesh-schakelaars automatisch herstellen
Detecteert bekende BLE Mesh-schakelaars die per ongeluk zijn gereset, koppelt ze opnieuw via de dichtstbijzijnde Xiaomi-gateway en herstelt naam, kamer en flex-modus.""",
    'pt': """\
Hub local xiaomihub
Automático: ativo se for encontrado
Hub central Xiaomi
Automático: ativo se for encontrado
Gateways com root
Automático: ativo se for encontrado
Anfitrião xiaomihub
Vazio = procurar automaticamente
Porta MQTT do xiaomihub
0 = predefinida
Hubs Aqara
Automático: ativo se um hub for encontrado ou indicado
Endereços dos hubs Aqara
Hubs a juntar aos encontrados, separados por vírgulas
Chave LAN Aqara
A palavra-passe do protocolo LAN que consta da app; vazio = só leitura
miio por LAN
Push da nuvem
Pedidos à nuvem (alternativa)
Intervalo de sondagem (s)
Só dispositivos sem push; 0 = desligado
Sondar só sem caminho local
Não sondar periodicamente os dispositivos acessíveis localmente; sondar só os que são apenas da nuvem e sem push
Região da nuvem
Usar o Bluetooth deste anfitrião
Procurar com o adaptador Bluetooth do anfitrião do Home Assistant
Tempo limite do pedido (s)
Espera máxima num caminho antes de passar ao seguinte
Ler dos caminhos com push
Um caminho que acabou de enviar push tem o estado atual; lê-lo não gera tráfego para o dispositivo
Cobrir leituras lentas
Se o primeiro caminho for mais lento do que o habitual, pergunta também ao seguinte; vence a primeira resposta
Cobrir também com a nuvem
Consome a quota de pedidos à nuvem
Falhas antes de um caminho pausar
Durante a pausa usam-se logo os outros caminhos
Pausa do caminho (s)
Depois um pedido de teste; se resultar, o caminho retoma
Ocultar entidades não padrão
As propriedades específicas do fabricante começam desativadas; ative-as no HA se for preciso
Nível do registo
Ligar o controlo por IA
Os pedidos de IA enviam os nomes e estados dos dispositivos permitidos para o serviço de IA configurado.
Endereço do serviço de IA
API compatível com OpenAI; vazio = procurar só neste computador (127.0.0.1:8092, :11434, :1234)
Chave do serviço de IA
Opcional; deixe vazio para um serviço local sem chave
Modelo de IA
Escolha na lista de modelos do serviço; vazio = o primeiro
Deixar a IA executar ações
Desligado = a IA, as regras e o mordomo não controlam nada
Mordomo IA
De vez em quando a IA procura ações seguras nos dispositivos permitidos e executa-as; tudo fica registado
Intervalo do mordomo IA (s)
Pelo menos 300 s
Hubs locais
Caminhos de ligação
Nuvem Xiaomi
Bluetooth
Encaminhamento
Entidades
Geral
Controlo por IA
Automático
Ligado
Desligado
Gateway de ar ZhongHong
Usar a gateway ZhongHong
Fica ativo quando um endereco e definido; a rede local nunca e verificada
Transporte
Usar UDP 43708 (<1 ms) em B17 e firmwares locais
Endereco da gateway
Escreva o IP da gateway; vazio = desligado
Porta da gateway
0 = predefinicao do protocolo (UDP 43708 / TCP 9999)
Numero da gateway
Endereco da gateway (0 em B17; detetado auto em UDP)
UDP direto (43708, recomendado)
TCP persistente (9999)
Navegação do painel
Ocultar separador Energia
Ocultar o separador Energia quando não usado (zero carga em segundo plano sem configuração)
Ocultar separador Ecossistemas
Ocultar o separador multi-ecossistema para uma vista apenas Mi Home
Ocultar separador Migração
Ocultar o assistente de migração após concluir
Ocultar separador IA
Ocultar o separador de controlo IA quando não usado
Protocolo de IA
auto escolhe OpenAI, Anthropic ou Ollama pelo endereço
Temperatura de amostragem
Controla a aleatoriedade (0 a 2; 0 para respostas estáveis)
Máximo de tokens de saída
0 = sem limite; até 32768
Turnos de histórico
Turnos recentes mantidos no Assist (0 = desligado, máx. 20)
Remover emojis das respostas
Remove símbolos emoji antes de responder ou falar
Ativar modo flex automaticamente nos interruptores
Ativa automaticamente o modo flex em todos os relés e interruptores compatíveis, incluindo novos dispositivos
Atribuir automaticamente a divisão mais próxima a novos dispositivos BLE/Mesh
Atribui automaticamente a novos dispositivos Bluetooth e Mesh sem divisão a divisão mais próxima da conta Xiaomi e do Home Assistant segundo o sinal do proxy, gateway e dispositivos próximos
Detetar e associar automaticamente novos dispositivos BLE/Mesh
Ao detetar novas emissões Bluetooth ou Mesh nas proximidades, sincroniza automaticamente novos dispositivos e chaves da conta Xiaomi, adota sensores sem encriptação e regista-os na casa
Autorreparação de interruptores BLE Mesh repostos
Deteta interruptores e relés BLE Mesh conhecidos repostos acidentalmente, volta a associá-los pelo gateway Xiaomi mais próximo e restaura nome, divisão e modo flex.""",
    'pt-BR': """\
Hub local xiaomihub
Automático: ativo se for encontrado
Hub central Xiaomi
Automático: ativo se for encontrado
Gateways com root
Automático: ativo se for encontrado
Host do xiaomihub
Vazio = procurar automaticamente
Porta MQTT do xiaomihub
0 = padrão
Hubs Aqara
Automático: ativo se um hub for encontrado ou informado
Endereços dos hubs Aqara
Hubs a adicionar além dos encontrados, separados por vírgulas
Chave LAN Aqara
A senha do protocolo LAN que fica no app; vazio = somente leitura
miio pela LAN
Push da nuvem
Solicitações à nuvem (alternativa)
Intervalo de consulta (s)
Somente dispositivos sem push; 0 = desligado
Consultar só sem caminho local
Não consultar periodicamente os dispositivos acessíveis localmente; consultar só os que são apenas da nuvem e sem push
Região da nuvem
Usar o Bluetooth deste host
Escanear com o adaptador Bluetooth do host do Home Assistant
Tempo limite da solicitação (s)
Espera máxima em um caminho antes de passar para o próximo
Ler dos caminhos com push
Um caminho que acabou de enviar push tem o estado atual; lê-lo não gera tráfego para o dispositivo
Cobrir leituras lentas
Se o primeiro caminho estiver mais lento que o normal, pergunta também ao próximo; vale a primeira resposta
Cobrir também com a nuvem
Consome a cota de solicitações à nuvem
Falhas antes de um caminho pausar
Durante a pausa, os outros caminhos são usados na hora
Pausa do caminho (s)
Depois uma solicitação de teste; se der certo, o caminho volta
Ocultar entidades fora do padrão
As propriedades específicas do fabricante começam desativadas; ative-as no HA se precisar
Nível do log
Ativar o controle por IA
As solicitações de IA enviam os nomes e estados dos dispositivos permitidos para o serviço de IA configurado.
Endereço do serviço de IA
API compatível com OpenAI; vazio = procurar só neste computador (127.0.0.1:8092, :11434, :1234)
Chave do serviço de IA
Opcional; deixe vazio para um serviço local sem chave
Modelo de IA
Escolha na lista de modelos do serviço; vazio = o primeiro
Deixar a IA executar ações
Desligado = a IA, as regras e o assistente não controlam nada
Assistente de IA
De vez em quando a IA procura ações seguras nos dispositivos permitidos e as executa; tudo fica registrado
Intervalo do assistente de IA (s)
No mínimo 300 s
Hubs locais
Caminhos de conexão
Nuvem Xiaomi
Bluetooth
Roteamento
Entidades
Geral
Controle por IA
Automático
Ligado
Desligado
Gateway de ar-condicionado ZhongHong
Usar o gateway ZhongHong
Fica ativo quando um endereco e definido; a rede local nunca e varrida
Transporte
Use UDP 43708 (<1 ms) em B17 e firmwares locais
Endereco do gateway
Digite o IP do gateway; vazio = desligado
Porta do gateway
0 = padrao do protocolo (UDP 43708 / TCP 9999)
Numero do gateway
Endereco do gateway (0 em B17; detectado auto em UDP)
UDP direto (43708, recomendado)
TCP persistente (9999)
Navegação do painel
Ocultar aba Energia
Ocultar a aba Energia quando não usada (zero uso em segundo plano se não configurada)
Ocultar aba Ecossistemas
Ocultar a aba multiecossistema para uma visualização apenas Mi Home
Ocultar aba Migrar
Ocultar a aba do assistente de migração após concluir
Ocultar aba IA
Ocultar a aba de controle IA quando não usada
Protocolo de IA
auto escolhe OpenAI, Anthropic ou Ollama pelo endereço
Temperatura de amostragem
Controla a aleatoriedade (0 a 2; 0 para respostas estáveis)
Máximo de tokens de saída
0 = sem limite; até 32768
Turnos de histórico
Turnos recentes mantidos no Assist (0 = desligado, máx. 20)
Remover emojis das respostas
Remove símbolos emoji antes de responder ou falar
Ativar modo flex automaticamente em interruptores
Ativa automaticamente o modo flex em todos os módulos relé e interruptores de parede compatíveis, incluindo novos dispositivos
Atribuir automaticamente o cômodo mais próximo a novos dispositivos BLE/Mesh
Atribui automaticamente a novos dispositivos Bluetooth e Mesh sem cômodo o cômodo mais próximo da conta Xiaomi e do Home Assistant conforme o sinal do proxy, gateway e dispositivos próximos
Descobrir e adicionar automaticamente novos dispositivos BLE/Mesh
Ao detectar novos anúncios Bluetooth ou Mesh por perto, sincroniza automaticamente novos dispositivos e chaves pareados na conta Xiaomi, adota sensores sem criptografia e os registra na casa
Autorrecuperação de interruptores BLE Mesh resetados
Detecta interruptores e relés BLE Mesh conhecidos resetados acidentalmente, refaz o pareamento pelo gateway Xiaomi mais próximo e restaura nome, cômodo e modo flex.""",
    'ru': """\
Локальный хаб xiaomihub
Авто: включено, если найден
Центральный хаб Xiaomi
Авто: включено, если найден
Шлюзы с root
Авто: включено, если найден
Адрес xiaomihub
Пусто = искать автоматически
MQTT-порт xiaomihub
0 = по умолчанию
Хабы Aqara
Авто: включено, если хаб найден или указан
Адреса хабов Aqara
Хабы, которые нужно добавить к найденным, через запятую
LAN-ключ Aqara
Пароль LAN-протокола из приложения; пусто = только чтение
miio по локальной сети
Облачные push-уведомления
Запросы к облаку (резерв)
Интервал опроса (с)
Только устройства без push; 0 = выключено
Опрашивать только без локального пути
Не опрашивать по расписанию устройства, доступные локально; опрашивать только облачные устройства без push
Регион облака
Использовать Bluetooth этого хоста
Сканировать Bluetooth-адаптером хоста Home Assistant
Тайм-аут запроса (с)
Самое долгое ожидание на одном пути, прежде чем перейти к следующему
Читать с путей с push
Путь, только что приславший push, хранит актуальное состояние; чтение с него не создаёт трафика к устройству
Подстраховывать медленное чтение
Если первый путь медленнее обычного, запрос уходит и на следующий; берётся первый ответ
Подстраховывать и через облако
Расходует квоту запросов к облаку
Сбоев до паузы пути
Во время паузы сразу используются другие пути
Пауза пути (с)
Затем один пробный запрос; при успехе путь возобновляется
Скрывать нестандартные сущности
Собственные свойства производителя изначально отключены; при необходимости включите их в HA
Уровень журнала
Включить управление ИИ
Запросы к ИИ передают названия и состояния разрешённых устройств выбранному сервису ИИ.
Адрес сервиса ИИ
OpenAI-совместимый API; пусто = искать только на этом компьютере (127.0.0.1:8092, :11434, :1234)
Ключ сервиса ИИ
Необязательно; для локального сервиса без ключа оставьте пустым
Модель ИИ
Выберите из списка моделей сервиса; пусто = первая
Разрешить ИИ выполнять действия
Выключено = ИИ, правила и помощник ничем не управляют
ИИ-помощник
Время от времени ИИ ищет безопасные действия на разрешённых устройствах и выполняет их; всё записывается в журнал
Интервал ИИ-помощника (с)
Не менее 300 с
Локальные хабы
Пути подключения
Облако Xiaomi
Bluetooth
Маршрутизация
Сущности
Общие
Управление ИИ
Авто
Вкл.
Выкл.
Шлюз кондиционера ZhongHong
Использовать шлюз ZhongHong
Включается после указания адреса; локальная сеть не сканируется
Транспорт
Для B17 и локальных прошивок использовать UDP 43708 (<1 ms)
Адрес шлюза
Укажите IP шлюза; пусто = выключено
Порт шлюза
0 = по умолчанию для протокола (UDP 43708 / TCP 9999)
Номер шлюза
Адрес шлюза (0 на B17; автоопределение по UDP)
UDP напрямую (43708, рекомендуется)
TCP постоянное (9999)
Навигация панели
Скрыть вкладку Энергия
Скрыть вкладку Энергия, если она не используется (нулевая нагрузка без настройки)
Скрыть вкладку Экосистемы
Скрыть вкладку мульти-экосистем для чистого режима Mi Home
Скрыть вкладку Миграция
Скрыть вкладку мастера переноса после завершения
Скрыть вкладку ИИ
Скрыть вкладку управления ИИ, если не используется
Протокол ИИ
auto определяет OpenAI, Anthropic или Ollama по адресу
Температура генерации
Управляет случайностью (от 0 до 2; 0 — стабильные ответы)
Макс. токенов ответа
0 = без ограничения; до 32768
Глубина истории диалога
Последние реплики для Assist (0 = выкл., макс. 20)
Удалять эмодзи из ответов
Очищает символы эмодзи перед ответом и озвучиванием
Автовключение режима Flex на выключателях
Автоматически включает режим Flex на всех поддерживаемых реле и настенных выключателях, включая новые устройства
Автоназначение ближайшей комнаты новым BLE/Mesh-устройствам
Автоматически сопоставляет новым устройствам Bluetooth и Mesh без комнаты ближайшую комнату аккаунта Xiaomi и Home Assistant по силе сигнала прокси, шлюза и соседних устройств
Автоматически находить и добавлять новые BLE/Mesh-устройства
При появлении новых объявлений Bluetooth или Mesh поблизости автоматически синхронизирует недавно привязанные устройства и ключи аккаунта Xiaomi, добавляет незашифрованные датчики и регистрирует их в доме
Автовосстановление сброшенных BLE Mesh-выключателей
Обнаруживает случайно сброшенные известные выключатели и реле BLE Mesh, повторно привязывает их через ближайший шлюз Xiaomi и восстанавливает имя, комнату и режим Flex.""",
    'tr': """\
xiaomihub yerel hub
Otomatik: bulunursa açık
Xiaomi merkezi hub
Otomatik: bulunursa açık
Root'lu ağ geçitleri
Otomatik: bulunursa açık
xiaomihub ana makinesi
Boş = otomatik bul
xiaomihub MQTT bağlantı noktası
0 = varsayılan
Aqara hub'ları
Otomatik: hub bulunursa veya girilirse açık
Aqara hub adresleri
Bulunanlara ek olarak eklenecek hub'lar, virgülle ayrılmış
Aqara LAN anahtarı
Uygulamadaki LAN protokolü parolası; boş = yalnızca okuma
LAN üzerinden miio
Bulut push
Bulut istekleri (yedek)
Yoklama aralığı (sn)
Yalnızca push'u olmayan cihazlar; 0 = kapalı
Yalnızca yerel yol yoksa yokla
Yerelde erişilebilen cihazları zamanlanmış olarak yoklama; yalnızca push'u olmayan bulut cihazlarını yokla
Bulut bölgesi
Bu ana makinenin Bluetooth'unu kullan
Home Assistant ana makinesinin Bluetooth bağdaştırıcısıyla tara
İstek zaman aşımı (sn)
Sonrakine geçmeden önce bir yolda en uzun bekleme
Push gönderen yollardan oku
Az önce push gönderen yolun durumu günceldir; okumak cihaza trafik oluşturmaz
Yavaş okumaları yedekle
İlk yol her zamankinden yavaşsa sonrakine de sorulur; ilk gelen yanıt kullanılır
Yedeklemeyi buluttan da yap
Bulut istek kotasını harcar
Bir yol duraklamadan önceki hata sayısı
Duraklama sırasında hemen diğer yollar kullanılır
Yol duraklaması (sn)
Ardından bir deneme isteği; başarılı olursa yol yeniden başlar
Standart olmayan varlıkları gizle
Üreticiye özgü özellikler devre dışı başlar; gerekirse HA'dan etkinleştirin
Günlük düzeyi
Yapay zekâ denetimini aç
Yapay zekâ istekleri, izin verilen cihazların adlarını ve durumlarını ayarlanan yapay zekâ hizmetine gönderir.
Yapay zekâ hizmetinin adresi
OpenAI uyumlu API; boş = yalnızca bu bilgisayarda ara (127.0.0.1:8092, :11434, :1234)
Yapay zekâ hizmeti anahtarı
İsteğe bağlı; anahtarsız yerel hizmet için boş bırakın
Yapay zekâ modeli
Hizmetin model listesinden seçin; boş = ilki
Yapay zekâ işlem yapabilsin
Kapalı = yapay zekâ, kurallar ve kâhya hiçbir şeyi denetlemez
Yapay zekâ kâhyası
Yapay zekâ ara sıra izin verilen cihazlarda güvenli işlemler arar ve uygular; hepsi denetim kaydına yazılır
Yapay zekâ kâhyası aralığı (sn)
En az 300 sn
Yerel hub'lar
Bağlantı yolları
Xiaomi bulutu
Bluetooth
Yönlendirme
Varlıklar
Genel
Yapay zekâ denetimi
Otomatik
Açık
Kapalı
ZhongHong klima ag gecidi
ZhongHong ag gecidini kullan
Bir adres girilince etkinlesir; yerel ag taranmaz
Baglanti turu
B17 ve yerel yazilimlarda UDP 43708 (<1 ms) kullan
Ag gecidi adresi
Ag gecidi IP'sini girin; bos = kapali
Ag gecidi baglanti noktasi
0 = protokol varsayilani (UDP 43708 / TCP 9999)
Ag gecidi numarasi
Ag gecidi adresi (B17'de 0; UDP'de otomatik)
UDP dogrudan (43708, onerilen)
TCP kalici (9999)
Panel gezinmesi
Enerji sekmesini gizle
Kullanılmıyorsa Enerji sekmesini gizle (yapılandırılmadığında arka plan yükü sıfır)
Ekosistemler sekmesini gizle
Saf Mi Home görünümü için çoklu ekosistem sekmesini gizle
Taşıma sekmesini gizle
Tamamlandıktan sonra taşıma yardımcısı sekmesini gizle
Yapay zekâ sekmesini gizle
Kullanılmıyorsa yapay zekâ kontrol sekmesini gizle
Yapay Zeka Protokolü
auto, adrese göre OpenAI, Anthropic veya Ollama seçer
Örnekleme Sıcaklığı
Yanıt çeşitliliğini ayarlar (0 ile 2 arası; 0 sabit çıktı verir)
Azami Çıktı Jetonu
0 = sınırsız; en fazla 32768
Sohbet Geçmişi Turu
Assist için tutulan son tur sayısı (0 = kapalı, en çok 20)
Yanıtlardan emojileri temizle
Yanıtlamadan veya seslendirmeden önce emoji sembollerini kaldırır
Anahtarlarda esnek modu otomatik etkinleştir
Desteklenen tüm röle ve duvar anahtarlarını otomatik olarak esnek moda alır ve yeni eklenen cihazlara da uygular
Yeni BLE/Mesh cihazlarını en yakın odaya otomatik ata
Odası atanmamış yeni Bluetooth ve Mesh cihazlarını proxy, ağ geçidi ve yakındaki cihazların sinyal gücüne göre en yakın Xiaomi hesabı ve Home Assistant odasına otomatik eşler
Yeni BLE/Mesh cihazlarını otomatik keşfet ve ekle
Yakında yeni Bluetooth veya Mesh yayını algılandığında, yeni eşleştirilmiş Xiaomi hesabı cihazlarını ve anahtarlarını otomatik eşitler, şifresiz sensörleri ekler ve eve kaydeder
Sıfırlanan BLE Mesh anahtarları otomatik onar
Yanlışlıkla fabrika ayarlarına döndürülen bilinen BLE Mesh anahtar ve röleleri algılar, en yakın Xiaomi ağ geçidiyle yeniden eşleştirip ad, oda ve esnek modu geri yükler.""",
    'zh-Hant': """\
xiaomihub 本機中樞
自動:找到時開啟
小米中樞閘道
自動:找到時開啟
已 root 的閘道
自動:找到時開啟
xiaomihub 位址
留空則自動尋找
xiaomihub MQTT 連接埠
0 = 預設
Aqara 閘道
自動:發現或填寫了閘道時開啟
Aqara 閘道位址
自動發現之外再加的閘道,以逗號分隔
Aqara 區域網路金鑰
米家/Aqara App 裡的區域網路通訊密碼;留空則唯讀
區域網路 miio
雲端推送
雲端請求(備援)
輪詢間隔(秒)
只輪詢沒有推送的裝置;0 = 關閉
僅在無本機連線時輪詢
有本機通道可達的裝置不再定時輪詢,僅輪詢純雲端無推送裝置
雲端區域
使用本機藍牙
使用 Home Assistant 主機的藍牙配接器掃描
單次請求逾時(秒)
一條通道最長等待多久再換下一條
優先讀取推送過的通道
剛推送過狀態的通道快取最新,讀取不打擾裝置
慢讀並行備選通道
第一條通道慢於平時時同時詢問下一條,先到先用
並行讀取也可用雲端
會消耗雲端呼叫額度
連續失敗幾次後暫停通道
暫停期間直接走其他通道
通道暫停時長(秒)
之後先試一次,成功就恢復
隱藏非標準實體
廠商私有屬性預設停用,可在 HA 中手動啟用
記錄等級
開啟 AI 控制
AI 請求會把允許 AI 控制的裝置名稱和狀態傳送到所設定的 AI 服務。
AI 服務位址
OpenAI 相容介面;留空則只在本機尋找(127.0.0.1:8092、:11434、:1234)
AI 服務金鑰
選填;不需要金鑰的本機服務請留空
AI 模型
從服務的模型清單中選擇;留空 = 清單中的第一個
允許 AI 執行操作
關閉後 AI、規則和管家都不會再控制任何裝置
AI 管家
定期讓 AI 在允許的裝置中找出安全的操作並執行,全部記錄在稽核中
AI 管家間隔(秒)
至少 300 秒
本機中樞
連線方式
小米雲端
藍牙
路由
實體
一般
AI 控制
自動
開啟
關閉
中弘/中宏中央空調網關
啟用中弘/中宏中央空調網關
填寫網關位址後生效;不掃描區域網路
通訊方式
B17 等本地固件用 UDP 43708 (<1 ms)
網關位址
手動填寫網關 IP;留空 = 關閉
網關連接埠
0 = 協定預設 (UDP 43708 / TCP 9999)
網關編號
網關位址 (B17 預設 0; UDP 自動識別)
UDP 直連 (43708, 建議)
TCP 長連線 (9999)
介面導覽
隱藏「能源」標籤頁
不需要國網/南網電費面板時可隱藏;未啟用時背景零開銷
隱藏「生態」標籤頁
僅管理米家裝置時可隱藏 ESPHome/HomeKit/Matter 等多生態頁籤
隱藏「遷移」標籤頁
完成切換後可隱藏切換助理頁籤
隱藏「AI」標籤頁
不使用 AI 控制時可隱藏
AI 協定
auto 會依據服務位址自動判斷 OpenAI、Anthropic 或 Ollama
取樣溫度
控制回覆隨機性 (0 到 2；0 表示穩定輸出)
最大輸出 Token 數
0 = 不限；上限 32768
對話記憶輪數
Assist 保留的近期對話輪數 (0 = 停用，最多 20)
移除回覆中的 Emoji
開啟後在回覆與語音播報前自動過濾表情符號
通斷器開關自動開啟靈動模式
開啟後自動將所有支援的通斷器與牆面開關設為靈動/凌動模式，新加入裝置也會自動套用
新增藍牙/Mesh 裝置自動就近分配房間
依據訊號最強的藍牙代理、網關與附近裝置自動配對米家帳戶及 Home Assistant 房間（僅對未分配房間的新裝置生效）
新藍牙/Mesh 裝置自動發現並加入
偵測到附近新藍牙或 Mesh 廣播時自動同步米家帳戶新裝置與金鑰、接入免密藍牙感測器並註冊到家庭
Mesh 通斷器重置自動自愈
偵測到已知藍牙 Mesh 通斷器或開關被連續按鍵誤重置後，自動調度就近小米藍牙 Mesh 網關重新配網加入小米帳號，並自動恢復預設名稱、所屬房間與靈動模式。""",
}

LANGS = tuple(_BLOBS)
_TEXTS_CACHE: dict[str, dict[str, str]] | None = None


def clear_texts_cache() -> None:
    """Drop the cached materialized translations dict."""
    global _TEXTS_CACHE
    _TEXTS_CACHE = None


def _build_texts() -> dict[str, dict[str, str]]:
    global _TEXTS_CACHE
    if _TEXTS_CACHE is None:
        _TEXTS_CACHE = {
            lang: dict(zip(IDS, blob.split("\n"), strict=True))
            for lang, blob in _BLOBS.items()
        }
    return _TEXTS_CACHE


def __getattr__(name: str) -> object:
    if name == "TEXTS":
        return _build_texts()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"TEXTS"})
