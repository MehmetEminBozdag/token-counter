// Tiny i18n: Turkish (default) and English. Keys are stable ids; missing keys fall back to English, then the key.
export type Lang = 'tr' | 'en'

let lang: Lang = 'tr'
try {
  const saved = localStorage.getItem('tc.lang')
  if (saved === 'en' || saved === 'tr') lang = saved
  else if (typeof navigator !== 'undefined' && !navigator.language.toLowerCase().startsWith('tr')) lang = 'en'
} catch { /* storage unavailable */ }

function markDocument(): void {
  if (typeof document !== 'undefined') document.documentElement.lang = lang
}
markDocument()

export function getLang(): Lang { return lang }
export function setLang(l: Lang): void {
  lang = l
  markDocument()
  try { localStorage.setItem('tc.lang', l) } catch { /* ignore */ }
}

const D: Record<string, [string, string]> = {
  // nav
  'nav.overview': ['Genel bakış', 'Overview'],
  'nav.sessions': ['Sohbetler', 'Sessions'],
  'nav.spend': ['Harcama', 'Spend'],
  'nav.optimize': ['Optimize', 'Optimize'],
  'nav.models': ['Modeller', 'Models'],
  'nav.compare': ['Karşılaştır', 'Compare'],
  'nav.plans': ['Planlar', 'Plans'],
  'nav.orkestra': ['Orkestra', 'Orkestra'],
  'nav.subagents': ['Alt ajanlar', 'Subagents'],
  'sa.lede': ['Alt ajan çağıran sohbetler: Claude Agent/Task, Codex alt iş parçacıkları ve komutla çalıştırılan agy, codex exec, claude -p, gemini. /orkestra ile yürütülen işler Orkestra bölümünde.',
    'Conversations that called subagents: Claude Agent/Task, Codex sub-threads and agy, codex exec, claude -p or gemini run from a shell. /orkestra jobs stay under Orkestra.'],
  'sa.title': ['Alt ajan çağıran sohbetler', 'Conversations with subagents'],
  'sa.empty': ['Bu dönemde alt ajan çağıran sohbet yok.', 'No conversation called a subagent in this period.'],
  'sa.agents': ['Alt ajanlar', 'Subagents'], 'sa.calls': ['Çağrı', 'Calls'], 'sa.subTokens': ['Alt ajan token', 'Subagent tokens'],
  'sa.total': ['Sohbet maliyeti', 'Conversation cost'], 'sa.open': ['Sohbette aç', 'Open in Sessions'],
  'sa.byTool': ['Araca göre çağrı', 'Calls by tool'], 'sa.note': ['Komutla çağrılan ajanların (agy, codex exec, claude -p) tokenları o araçta harcanır; burada yalnız çağrı sayısı görünür. Claude alt ajan tokenları sohbetin maliyetine dahildir.',
    'Agents run from a shell (agy, codex exec, claude -p) spend tokens in their own tool; only call counts appear here. Claude subagent tokens are included in the conversation cost.'],
  'tool.agy': ['Antigravity', 'Antigravity'], 'tool.gemini': ['Gemini CLI', 'Gemini CLI'],
  'nav.settings': ['Ayarlar', 'Settings'],
  'nav.addons': ['Ekler', 'Add-ons'],
  // period / tools
  'p.today': ['Bugün', 'Today'], 'p.7d': ['7G', '7D'], 'p.30d': ['30G', '30D'], 'p.month': ['Ay', 'Month'],
  'p.6m': ['6A', '6M'], 'p.all': ['Tümü', 'All'],
  'p.today.long': ['Bugün', 'Today'], 'p.7d.long': ['Son 7 gün', 'Last 7 days'], 'p.30d.long': ['Son 30 gün', 'Last 30 days'],
  'p.month.long': ['Bu ay', 'This month'], 'p.6m.long': ['Son 6 ay', 'Last 6 months'], 'p.all.long': ['Tüm zamanlar', 'All time'],
  'tool.all': ['Tüm araçlar', 'All tools'], 'tool.claude': ['Claude Code', 'Claude Code'], 'tool.codex': ['Codex', 'Codex'], 'tool.antigravity': ['Antigravity', 'Antigravity'], 'tu.antigravity': ['Antigravity', 'Antigravity'],
  'tool.other': ['Diğer (OpenClaw…)', 'Other (OpenClaw…)'], 'tu.other': ['Diğer', 'Other'],
  // common
  'refresh': ['Yenile', 'Refresh'], 'refreshing': ['Yenileniyor…', 'Refreshing…'],
  'updated': ['güncellendi', 'updated'], 'loading': ['Kayıtlar okunuyor…', 'Reading local logs…'],
  'loading.cold': ['İlk hesap biraz sürebilir; sonraki açılışlar önbellekten gelir.', 'First run takes a while; later launches use the cache.'],
  'cost': ['Maliyet', 'Cost'], 'tokens': ['Token', 'Tokens'], 'calls': ['İstek', 'Calls'], 'sessions': ['Sohbet', 'Sessions'],
  'input': ['Girdi', 'Input'], 'output': ['Çıktı', 'Output'], 'cacheRead': ['Cache okuma', 'Cache read'],
  'cacheWrite': ['Cache yazma', 'Cache write'], 'cacheHit': ['Cache isabeti', 'Cache hit'],
  'active': ['Aktif süre', 'Active time'], 'project': ['Proje', 'Project'], 'model': ['Model', 'Model'],
  'tool': ['Araç', 'Tool'], 'share': ['Pay', 'Share'], 'other': ['Diğer', 'Other'], 'none': ['Kayıt yok', 'No data'],
  'none.period': ['Bu dönemde kayıt yok.', 'Nothing recorded in this period.'],
  'apiEq': ['API eşdeğeri', 'API equivalent'],
  'apiEq.note': ['Kayıtlı tokenların güncel standart API tarifesiyle karşılığı; abonelik faturası değildir.',
    'Recorded tokens priced at current standard API rates; not your subscription bill.'],
  'estimated': ['tahmini', 'estimated'], 'partial': ['kısmi', 'partial'], 'unpriced': ['fiyatsız istek', 'unpriced calls'],
  'perDay': ['gün', 'day'], 'avgDay': ['Gün ort.', 'Avg/day'], 'peak': ['Zirve', 'Peak'], 'yesterday': ['Dün', 'Yesterday'],
  // overview
  'ov.activity': ['Günlük etkinlik', 'Daily activity'], 'ov.activeDays': ['aktif gün', 'active days'],
  'ov.streak': ['gün seri', 'day streak'], 'ov.longest': ['en uzun', 'longest'],
  'ov.efficiency': ['Verim', 'Efficiency'], 'ov.oneShot': ['Tek geçiş', 'One-shot'],
  'ov.oneShot.note': ['Düzenleme sonrası tekrar düzenleme olmayan tur oranı; kalite puanı değildir.',
    'Edit turns not re-edited after a shell run; not a quality score.'],
  'ov.mtd': ['Ay başından beri', 'Month to date'], 'ov.projected': ['Ay sonu tahmini', 'Projected month'],
  'ov.vsPrev': ['geçen ayın aynı dönemi', 'same span last month'], 'ov.daily': ['Günlük harcama', 'Daily spend'], 'ov.hourly': ['Saatlik harcama (bugün)', 'Hourly spend (today)'],
  'ov.driver': ['En büyük kalem', 'Biggest driver'], 'ov.byTool': ['Araca göre', 'By tool'],
  'ov.topSessions': ['En pahalı sohbetler', 'Most expensive sessions'], 'ov.topProjects': ['Projeler', 'Projects'],
  'ov.waste': ['İyileştirme sinyalleri', 'Improvement signals'], 'ov.review': ['İncele', 'Review'],
  // spend
  'sp.dailyByModel': ['Modele göre günlük harcama', 'Daily spend by model'], 'sp.hourlyByModel': ['Modele göre saatlik harcama (bugün)', 'Hourly spend by model (today)'], 'sp.byProject': ['Projeye göre', 'By project'],
  'sp.flow': ['Maliyet akışı · model → proje', 'Cost flow · model → project'],
  'sp.byBranch': ['Git dalına göre', 'By git branch'], 'sp.noBranch': ['Bu dönemde dal bilgisi olan harcama yok', 'No spend with a known branch in this period'],
  'sp.branchCoverage': ['harcamanın {p} kadarında dal biliniyor', 'branch known for {p} of spend'],
  'sp.branchCoverage.note': ['Claude Code her mesajda, Codex oturum başında dalı kaydeder. Git deposu olmayan klasörler, Antigravity ve CodeBurn\'den aktarılan geçmiş dalsız sayılır.', 'Claude Code records the branch on every message, Codex at session start. Non-git folders, Antigravity and imported CodeBurn history have no branch.'], 'sp.byTool': ['Araca göre', 'By tool'],
  'sp.top': ['ilk', 'top'],
  // optimize
  'op.findings': ['bulgu', 'findings'], 'op.signal': ['İsraf olası sinyaldir; tamamının kaldırılabileceği iddia edilmez.',
    'Waste is a possible signal; removing all of it is not claimed.'],
  'op.sessions': ['sohbette', 'sessions'], 'op.tokens': ['tahmini token', 'est. tokens'], 'op.fix': ['Öneri', 'Suggestion'],
  'op.examples': ['Örnek sohbetler', 'Example sessions'], 'op.level.yuksek': ['Yüksek', 'High'],
  'op.level.orta': ['Orta', 'Medium'], 'op.level.dusuk': ['Düşük', 'Low'],
  'op.forks': ['Kopya (fork) sohbetler analiz toplamlarına eklenmez.', 'Forked sessions are excluded from analysis totals.'],
  'op.contextHeavy': ['Bağlamı ağır sohbetler', 'Context-heavy sessions'],
  // waste ids
  'w.uzun-arac-ciktisi': ['Uzun araç çıktısı', 'Long tool output'],
  'w.uzun-arac-ciktisi.fix': ['Araç çıktısında hedefli arama, satır aralığı veya özet seçin.', 'Prefer targeted search, line ranges or summaries over full tool output.'],
  'w.arac-ciktisi-agirligi': ['Araç çıktısı bağlamı dolduruyor', 'Tool output dominates context'],
  'w.arac-ciktisi-agirligi.fix': ['Büyük çıktıları dosyaya yazıp yalnız gereken kısmı okuyun.', 'Write large outputs to a file and read only what you need.'],
  'w.tekrar-okuma': ['Aynı dosya tekrar okunuyor', 'Same files re-read'],
  'w.tekrar-okuma.fix': ['Dosyayı bir kez okuyup notu bağlamda tutun; değişmeyen dosyayı yeniden okumayın.', 'Read once and keep notes; avoid re-reading unchanged files.'],
  'w.gereksiz-dizin': ['Gereksiz dizin taraması', 'Unneeded directory scans'],
  'w.gereksiz-okuma': ['Üretilmiş veya bağımlılık dizini okuması', 'Reads in generated or dependency folders'],
  'w.gereksiz-okuma.fix': ['Aramayı kaynak dizinleriyle sınırlayın; node_modules, dist, .git gibi dizinleri dışarıda bırakın.', 'Limit searches to source folders; leave out node_modules, dist, .git and the like.'],
  // context breakdown parts (ids from the core)
  'cx.system': ['Sistem', 'System'], 'cx.developer': ['Geliştirici', 'Developer'], 'cx.user': ['Kullanıcı metni', 'User text'],
  'cx.assistant': ['Asistan metni', 'Assistant text'], 'cx.reasoning': ['Akıl yürütme', 'Reasoning'],
  'cx.image': ['Görsel (token bilinmiyor)', 'Image (tokens unknown)'], 'cx.toolcall': ['Araç çağrısı', 'Tool call'],
  'cx.toolresult': ['Araç çıktısı', 'Tool output'], 'cx.compaction': ['Sıkıştırma özeti', 'Compaction summary'],
  'cx.meta': ['Meta kayıt', 'Meta record'],
  // Orkestra job types (isTuru)
  'jt.kesif': ['keşif', 'exploration'], 'jt.kod': ['kod', 'code'], 'jt.hassas': ['hassas', 'sensitive'],
  'jt.inceleme': ['inceleme', 'review'], 'jt.kritik': ['kritik', 'critical'], 'jt.frontend': ['frontend', 'frontend'],
  'jt.test': ['test', 'test'], 'jt.ikinci-goz': ['ikinci göz', 'second look'], 'jt.plan': ['plan', 'plan'],
  // models
  'mo.count': ['{n} model', '{n} models'], 'mo.byModel': ['Modele göre', 'By model'], 'mo.byTask': ['Görev türüne göre', 'By task'],
  'mo.costPerCall': ['İstek başı', 'Per call'], 'mo.outPerCall': ['Çıktı/istek', 'Output/call'],
  // compare
  'cmp.pick': ['Karşılaştırılacak iki model', 'Two models to compare'], 'cmp.sample': ['örnek', 'sample'],
  'cmp.lowSample': ['Az örnek: farklar rastlantısal olabilir.', 'Small sample: differences may be noise.'],
  'cmp.retries': ['Yeniden düzenleme', 'Re-edits'],
  // plans
  'pl.limits': ['Kullanım limitleri', 'Usage limits'], 'pl.recorded': ['kayıt', 'recorded'],
  'pl.resets': ['sıfırlanma', 'resets'],
  'pl.wasReset': ['yenilendi', 'reset'],
  'pl.estimated': ['tahmini', 'estimated'], 'pl.estimatedNote': ['Claude kullanım yüzdesini yerelde yazmıyor: geçmiş {n} limit kesintisinden önceki 5 saatlik harcamanın ortancası (~{limit}) limit sayıldı; bu pencerede {cur}.', 'Claude records no usage percentage locally: the median spend in the 5 hours before {n} past limit stops (~{limit}) is taken as the limit; this window: {cur}.'],
  'rs.tag': ['limitte', 'on the limit'],
  'rs.title': ['Limitte kalan görevler · {n}', 'Stopped on the limit · {n}'], 'rs.stopped': ['kesildi', 'stopped'],
  'rs.resets': ['{at} yenilenir', 'resets {at}'], 'rs.wasReset': ['{at} yenilendi', 'reset at {at}'], 'rs.resetUnknown': ['yenilenme saati bilinmiyor', 'reset time unknown'],
  'rs.will': ['{at} sonra kendiliğinden devam edecek', 'will continue by itself after {at}'], 'rs.soon': ['birazdan devam ettirilecek ({at})', 'continuing shortly ({at})'],
  'rs.wont': ['devam ettirilmeyecek', 'will not be continued'], 'rs.ask': ['Limit yenilenince devam ettireyim mi?', 'Continue it when the limit resets?'],
  'rs.running': ['devam ettiriliyor…', 'continuing…'], 'rs.done': ['devam ettirildi', 'continued'], 'rs.skipped': ['kendiliğinden devam etti (mesaj gönderilmedi)', 'continued by itself (nothing sent)'],
  'rs.auth': ['{tool} CLI\'de oturum açık değil: terminalde bir kez giriş yap, sonra "Şimdi devam ettir"', '{tool} CLI is not signed in: sign in once in a terminal, then "Continue now"'],
  'rs.retry': ['limit henüz yenilenmemiş, {at} tekrar denenecek', 'limit not reset yet, retrying at {at}'], 'rs.failed': ['devam ettirilemedi', 'could not continue'],
  'rs.yes': ['Yenilenince devam et', 'Continue on reset'], 'rs.no': ['Hayır', 'No'], 'rs.cancel': ['Vazgeç', 'Cancel'], 'rs.now': ['Şimdi devam ettir', 'Continue now'],
  'rs.lowTitle': ['{tool} 5 saatlik limit %{p} dolu', '{tool} 5-hour limit {p}% used'], 'rs.lowAsk': ['Çalışan {n} görev limite takılırsa yenilenince devam ettireyim mi?', 'If the {n} running tasks hit the limit, continue them when it resets?'],
  'st.resume': ['Limit bitince devam', 'Continue after the limit'],
  'st.resume.ask': ['Her sohbette sor', 'Ask per conversation'], 'st.resume.low': ['Limit azalınca sor', 'Ask when the limit runs low'], 'st.resume.always': ['Hep devam et', 'Always continue'],
  'st.resume.askNote': ['Bir görev limite takılınca bildirim gelir; menüde "Yenilenince devam et" dediklerin limit yenilenince kendiliğinden sürer.', 'When a task stops on the limit you get a notification; the ones you approve in the menu continue when the limit resets.'],
  'st.resume.lowNote': ['5 saatlik limit eşiği geçince çalışan görevler için önceden sorar (Claude yüzdesi tahmini); takılan ama sorulmamış görevler için kesilince sorar.', 'Asks ahead for running tasks once the 5-hour window passes the threshold (Claude: estimated); stopped tasks not asked about are asked about when they stop.'],
  'st.resume.alwaysNote': ['Sormaz: limite takılan her görev limit yenilenince kendiliğinden sürer.', 'No questions: every task stopped on the limit continues when it resets.'],
  'st.resume.threshold': ['Eşik', 'Threshold'],
  'st.resume.safety': ['Görev kendi izin kipiyle sürer (yükseltilmez); göndermeden önce kayıt yeniden okunur, sohbet kendiliğinden ya da senin mesajınla devam etmişse (Claude masaüstü kendi "devam" mesajını yollar) hiçbir şey gönderilmez; her kesintiye en çok bir mesaj. Yalnız Token Counter açıkken çalışır; Claude için `claude` CLI\'de oturum açık olmalı.', 'A task resumes with its own permission mode (never raised); the log is read again right before sending and nothing is sent if the conversation already went on (the Claude desktop app sends its own "continue"); at most one message per stop. Runs only while Token Counter runs; Claude needs the `claude` CLI signed in.'], 'pl.left': ['kaldı', 'left'], 'pl.w.5h': ['5 saatlik pencere', '5-hour window'], 'pl.w.weekly': ['Haftalık', 'Weekly'],
  'pl.stale': ['Değer Codex\'in son oturum kaydından gelir; eski olabilir.', 'Read from Codex\'s last session log; may be stale.'],
  'pl.subscription': ['Abonelik değeri', 'Subscription value'],
  'pl.subscription.note': ['Seçtiğin aylık plan ücretine karşı bu ayki API eşdeğeri. Plan seçimi yalnız bu cihazda saklanır.',
    'This month\'s API equivalent versus your plan price. Plan choice is stored on this device only.'],
  'pl.plan': ['Plan', 'Plan'], 'pl.none': ['Plan yok', 'No plan'], 'pl.multiple': ['değer', 'value'],
  'pl.noLimits': ['Limit kaydı bulunamadı.', 'No limit record found.'],
  // sessions
  'se.search': ['Sohbet veya proje ara…', 'Search sessions or projects…'], 'se.tasks': ['Görevler', 'Tasks'], 'se.idle': ['Boşta', 'Idle'],
  'se.forks': ['Çatallar', 'Forks'], 'se.original': ['Asıl sohbet', 'Original'], 'se.forksHint': ['Bu sohbetten çatallanan sohbetler; satır ailenin toplamını gösterir', 'Conversations forked from this one; the row shows the family total'],
  'se.forksNote': ['satırdaki süre, çağrı, token ve maliyet asıl sohbet + çatalların toplamı; ortak geçmiş bir kez sayılır', 'the row sums the original and its forks; shared history counts once'],
  'se.breaks': ['{n} uzun ara sıkıştırıldı, üzerine gel', '{n} long breaks compressed, hover for time'],
  'se.context': ['Bağlam dökümü', 'Context breakdown'], 'se.context.note': ['Kayıttan görülebilen içerik; sağlayıcının tam canlı bağlamı değildir. Karakter/4 yaklaşık ölçü.',
    'Content visible in the log, not the provider\'s exact live window. Approx. chars/4.'],
  'se.subs': ['Alt ajan sohbetleri', 'Subagent runs'], 'se.subsHint': ['Bu sohbetin komutla başlattığı ajan sohbetleri (lane, codex exec, claude -p, agy); satır toplamı içerir', 'Agent runs this conversation started from a command (lane, codex exec, claude -p, agy); the row includes them'],
  'se.inherited': ['{n} görev asıl sohbetten (süre ve maliyet orada sayılır)', '{n} tasks from the original (time and cost counted there)'],
  'se.fromOriginal': ['Asıl sohbetten', 'From the original'],
  'se.withAgents': ['ajanlar dahil', 'with agents'], 'se.workBy': ['Kim ne kadar çalıştı', 'Who worked how long'],
  'se.self': ['Sohbetin kendisi', 'The conversation itself'],
  'se.history': ['yalnız geçmiş', 'history only'], 'se.fork': ['kopya görev düşüldü', 'fork tasks removed'],
  'se.models': ['Modeller', 'Models'], 'se.effort': ['Effort', 'Effort'], 'se.prompt': ['İstem', 'Prompt'],
  'se.range': ['aralık', 'range'], 'se.coverage.ozet': ['yalnız özet', 'summary only'],
  'se.coverage.kismi': ['kısmi fiyat', 'partly priced'], 'se.coverage.tam': ['tam', 'complete'],
  'se.provider': ['Sağlayıcı kaydı', 'Provider record'],
  // orkestra
  'or.title': ['Orkestra lane kayıtları', 'Orkestra lane records'],
  'or.lede': ['/orkestra skill\'inin çoklu ajan işleri. Her iş, şef + lane\'lerden oluşur.',
    'Multi-agent jobs from the /orkestra skill: a chief plus lanes.'],
  'or.empty': ['Henüz orkestra kaydı yok. Kayıtlar projelerdeki .orkestra/ klasörlerinden okunur.',
    'No Orkestra records yet. They are read from .orkestra/ folders in your projects.'],
  'or.lanes': ['lane', 'lanes'], 'or.running': ['çalışıyor', 'running'], 'or.done': ['bitti', 'done'],
  'or.brief': ['Brif', 'Brief'], 'or.report': ['Rapor', 'Report'],
  // settings
  'st.language': ['Dil', 'Language'], 'st.theme': ['Tema', 'Theme'], 'st.theme.system': ['Sistem', 'System'],
  'st.theme.light': ['Açık', 'Light'], 'st.theme.dark': ['Koyu', 'Dark'],
  'st.data': ['Veri', 'Data'], 'st.config': ['Ayar dosyası', 'Config file'], 'st.projectsRoot': ['Proje kökü', 'Projects root'],
  'st.pricing': ['Fiyatlandırma', 'Pricing'], 'st.privacy': ['Gizlilik', 'Privacy'],
  'st.privacy.text': ['Token Counter yalnız bu bilgisayardaki oturum kayıtlarını okur. Ağ isteği, telemetri, sunucu veya port yoktur.',
    'Token Counter only reads session logs on this computer. No network requests, telemetry, server or open port.'],
  'st.forceRefresh': ['Önbelleği yok sayıp yeniden hesapla', 'Recompute ignoring cache'],
  'st.about': ['Hakkında', 'About'],
  'st.credit': ['Arayüz ve fiyatlandırma yaklaşımı CodeBurn (MIT) çalışmasından uyarlanmıştır.',
    'UI and pricing approach adapted from CodeBurn (MIT).'],
  // tables
  'tbl.filter': ['Filtrele', 'Filter'], 'tbl.all': ['Tümü', 'All'], 'tbl.none': ['Hiçbiri', 'None'],
  'tbl.only': ['Yalnız görünenler', 'Only shown'], 'tbl.search': ['Ara…', 'Search…'], 'tbl.reset': ['Sıfırla', 'Reset'],
  'tbl.single': ['Bu sütunda tek değer var.', 'This column has a single value.'],
  'tbl.filters': ['Filtreler', 'Filters'], 'tbl.filtersHint': ['Sütun filtre düğmelerini göster/gizle (etkin filtre her zaman görünür)', 'Show/hide column filter buttons (an active filter always shows)'],
  'tbl.resize': ['Sürükle: genişlik · çift tıkla: içeriğe sığdır / geri al', 'Drag: width · double-click: fit content / undo'],
  'tbl.clear': ['Filtreleri temizle', 'Clear filters'], 'tbl.filtered': ['filtre', 'filters'],
  'se.untitled': ['(başlıksız)', '(untitled)'],
  'se.allProjects': ['Tüm projeler', 'All projects'], 'se.last': ['Son', 'Last'], 'se.calls': ['Çağrı', 'Calls'],
  'or.open': ['Aç / kapat', 'Expand / collapse'], 'or.pickLane': ['Brif ve raporu görmek için bir lane satırına tıkla.',
    'Click a lane row to see its brief and report.'],
  // menu bar
  'tr.running': ['çalışıyor', 'running'], 'tr.waiting': ['cevap bekliyor', 'waiting for you'],
  'tr.question': ['soru soruldu, cevap bekliyor', 'asked you a question'], 'tr.approval': ['onay bekliyor', 'needs approval'],
  'tr.unread': ['okunmadı', 'unread'], 'tr.done': ['bitti', 'done'], 'tr.idle': ['durdu', 'stopped'],
  'tr.subs': ['{n} alt sohbet', '{n} sub-chats'], 'tr.sub.run': ['alt çalıştırma', 'run'], 'tr.sub.copy': ['kopya', 'copy'], 'tr.sub.agent': ['alt ajan', 'subagent'],
  'tr.subsBusy': ['{n} çalışıyor', '{n} running'],
  'tr.partOf': ['şunun parçası', 'part of'],
  'tr.quiet': ['Şu an çalışan ya da bekleyen sohbet yok', 'Nothing running or waiting right now'],
  'tr.none': ['Son 7 günde sohbet yok', 'No conversations in the last 7 days'],
  'tr.openIn': ['{app} içinde aç', 'Open in {app}'],
  'tu.usage': ['Kullanım', 'Usage'], 'tu.lastDays': ['Son {n} gün', 'Last {n} days'], 'tu.vsPrior': ['önceki {n} güne göre', 'vs prior {n}d'],
  'cb.tagline': ['Yapay zekâ kullanımın, kalem kalem', 'Your AI usage, itemized'],
  'cb.atLeast': ['en az {n} sohbet', 'at least {n} sessions'],
  'cb.chip.chats': ['Sohbetler', 'Sessions'], 'cb.chip.trend': ['Trend', 'Trend'], 'cb.chip.calendar': ['Takvim', 'Calendar'],
  'cb.chip.forecast': ['Tahmin', 'Forecast'], 'cb.calendar.lede': ['Son 15 hafta', 'Last 15 weeks'],
  'cb.streak': ['Seri', 'Streak'], 'cb.days': ['gün', 'days'], 'cb.toGo': ['Kalan', 'To go'], 'cb.daysLeft': ['{n} gün kaldı', '{n} days left'],
  'cb.tips': ['Senin için ipuçları', 'Tips for you'], 'cb.signals': ['sinyal', 'signals'],
  'cb.working': ['İyi gidenler', "What's working"], 'cb.improve': ['İyileştirilebilir', 'Could improve'],
  'cb.tip.cache': ['Cache isabeti {p}: istemlerin çoğu cache\'ten okunuyor', 'Cache hit at {p}: most prompts reuse cache'],
  'cb.tip.oneShot': ['{p} tek geçiş: düzenlemeler ilk denemede oturuyor', '{p} one-shot: edits land first try'],
  'cb.tip.streak': ['{n} günlük kullanım serisi', '{n}-day usage streak'],
  'cb.tip.down': ['Harcama önceki 7 güne göre {p} düştü', 'Spend down {p} vs the previous 7 days'],
  'cb.risks': ['Riskler', 'Risks'],
  'cb.risk.up': ['Harcama önceki 7 güne göre {p} arttı', 'Spend up {p} vs the previous 7 days'],
  'cb.risk.cache': ['Cache isabeti yalnız {p}: soğuk istemler için ödeme yapılıyor', 'Cache hit only {p}: paying for cold prompts'],
  'cb.risk.oneShot': ['{p} tek geçiş: çok fazla yeniden deneme', '{p} one-shot: lots of iteration'],
  'cb.risk.pace': ['Bu ay geçen ayın aynı dönemine göre {p} fazla; ay sonu tahmini {v}', 'This month is {p} ahead of the same span last month; on pace for {v}'],
  'cb.full': ['Tam rapor', 'Full report'],
  'tu.all': ['Tümü', 'All'], 'tu.claude': ['Claude', 'Claude'], 'tu.codex': ['Codex', 'Codex'],
  'tu.avg': ['Ort./gün', 'Avg/day'], 'tu.projects': ['Projeler', 'Projects'],
  'tr.markAll': ['Tümünü okundu say', 'Mark all read'], 'tr.open': ['Uygulamayı aç', 'Open app'], 'tr.quit': ['Çık', 'Quit'],
  // CodeBurn-rule accounting
  'st.method': ['Hesap yöntemi', 'Accounting'],
  'st.method.text': ['Çağrı, token ve maliyet CodeBurn v0.9.27 kurallarıyla hesaplanır (bağımsız uygulama): alt ajanlar dahil tüm Claude Code kayıtları, mesaj kimliğiyle tekilleştirme, Codex kümülatif sayaç tekilleştirmesi ve LiteLLM fiyat anlık görüntüsü. Silinen ham kayıtların çağrıları defterde kalır.',
    'Calls, tokens and cost follow CodeBurn v0.9.27 rules (independent implementation): every Claude Code transcript incl. subagents, message-id dedup, Codex cumulative-counter dedup and the LiteLLM price snapshot. Calls from deleted raw logs stay in the ledger.'],
  'st.zst': ['Sıkıştırılmış Codex kayıtlarını say', 'Count compressed Codex logs'],
  'st.zst.note': ['Codex eski oturumlarını .jsonl.zst olarak sıkıştırır. CodeBurn yeni hesapta bunları atlar; kapatırsan sonuç CodeBurn\'ün taze hesabıyla birebir aynı olur.',
    'Codex compresses older sessions to .jsonl.zst. CodeBurn skips them on a fresh parse; turn this off to match CodeBurn\'s fresh numbers exactly.'],
  'st.zst.unreadable': ['{n} sıkıştırılmış kayıt okunamadı: Python 3.14+ gerekir.', '{n} compressed logs unreadable: needs Python 3.14+.'],
  'st.imported': ['CodeBurn geçmişi', 'CodeBurn history'],
  'st.imported.text': ['Ham kaydı silinmiş günler için CodeBurn gün önbelleğinden ({source}, {date}) içe aktarıldı. Yalnız eksik kalan kısım eklendi; kendi saydığımız çağrıların yerine geçmez. Sohbetler listesinde "CodeBurn" projesi olarak görünür.',
    'Imported once from CodeBurn\'s day cache ({source}, {date}) for days whose raw logs are gone. Only the shortfall was added; it never replaces calls counted here. Shows up as the "CodeBurn" project.'],
  'st.unpriced': ['Fiyatı bilinmeyen modeller', 'Models without a price'],
  // errors
  'err.title': ['Veri okunamadı', 'Could not read data'],
  'err.python_missing': ['Python 3 bulunamadı. Python 3.9+ kurup uygulamayı yeniden açın.', 'Python 3 not found. Install Python 3.9+ and reopen.'],
  'err.notauri': ['Bu arayüz Token Counter uygulaması içinde çalışır.', 'This UI runs inside the Token Counter app.'],
  'err.retry': ['Tekrar dene', 'Try again'], 'err.stale': ['Yenileme başarısız; son başarılı veri gösteriliyor.', 'Refresh failed; showing last good data.'],
}

export function t(key: string, vars?: Record<string, string | number>): string {
  const e = D[key]
  let s = e ? (lang === 'tr' ? e[0] : e[1]) : key
  if (vars) for (const [k, v] of Object.entries(vars)) s = s.replace(`{${k}}`, String(v))
  return s
}

export function has(key: string): boolean { return key in D }
