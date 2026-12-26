[Tüm platformları gör](/download)

Skynet Mac uygulaması Skynet'i kendi bilgisayarınızda çalıştırır. Yerel çalıştırmalarda model çağrılarını kendi sağlayıcı anahtarınız öder ve Skynet model ücreti almaz. Önerici gibi bir kodlama ajanı, Mac'inizde oturum açılmış bir kodlama CLI'ı üzerinde çalışabilir ve onu CLI planınız öder. Uygulamayı barındırılan Skynet hesabınıza da bağlayabilirsiniz.

## Gereksinimler

- Apple silicon ve macOS 26 veya daha yenisi olan bir Mac. Intel için derleme yoktur.
- Docker gerekmez. Uygulama Apple `container` çalışma ortamını içerir. Bu ortam Postgres'i ve her işin sandbox'ını kendi hafif Linux VM'inde çalıştırır. Yönetici parolası gerekmez.
- İlk açılışta ağ bağlantısı. Uygulama bir Linux çekirdeği ve Postgres imajını indirir.
- Oturum açılmış bir kodlama CLI'ı:
  - Claude Code (`claude`) 2.1.226 veya daha yenisi, ya da
  - Codex (`codex`) 0.160.0 veya daha yenisi.

> [!WARNING]
> Codex bir ChatGPT oturumu kullanmalıdır. API anahtarıyla açılan oturum geçerli sayılmaz. macOS Anahtar Zinciri'nde tutulan bir oturum da geçerli sayılmaz.

### Codex'i kurun

Codex kimlik bilgilerini bir dosyada tutmalıdır. İlk açılıştan önce şu adımları uygulayın:

1. `~/.codex/config.toml` dosyasını açın ve şu satırı ekleyin:

```toml
cli_auth_credentials_store = "file"
```

2. ChatGPT hesabınızla oturum açın:

```bash
codex login
```

## Uygulamayı yükleyin

Derlemeler ad hoc olarak imzalanır ve noter onaylı (notarized) değildir. Karantina işaretini kaldırana kadar macOS onları engeller.

1. `.dmg` dosyasını açın.
2. **Skynet** uygulamasını **Applications** klasörüne sürükleyin.
3. Terminal'de şu komutu çalıştırın:

```bash
xattr -dr com.apple.quarantine /Applications/Skynet.app
```

4. Skynet'i **Applications** klasöründen açın.

> [!NOTE]
> İlk açılış birkaç dakika sürer. Uygulama Linux çekirdeğini ve Postgres imajını indirir, sandbox imajını yükler ve Python paketlerini kurar.

## Açılışta ne olur

Uygulama şu adımları sırayla uygular:

1. CLI'nızı bulabilmek için oturum açma kabuğunuzdaki `PATH` değerini okur.
2. macOS'u denetler ve içerdiği Apple `container` çalışma ortamını başlatır. Ardından kodlama CLI'nızı denetler.
3. Yerel bir Postgres veritabanını kendi Linux VM'inde başlatır.
4. İçerdiği `skynet-local-sandbox` sandbox imajını yükler. Her iş kendi Linux VM'inde çalışır.
5. Veritabanı şemasını günceller.
6. Yerel API'yi ve web uygulamasını başlatır ve web uygulamasını pencerede gösterir.

### Başlangıç kontrolleri

Uygulama bir kontrol listesi gösterir: **Container runtime**, **Coding CLI**, **Signed in**, **Usage limit**, **Local services** ve **Account**. Bir kontrol başarısız olursa uygulama ne yapmanız gerektiğini söyleyen bir ekran gösterir:

| Ekran                            | Ne yapmalı                                                                        |
| -------------------------------- | --------------------------------------------------------------------------------- |
| **Update macOS**                 | macOS 26 veya daha yeni bir sürüme güncelleyin.                                   |
| **Start the container runtime**  | Ağ bağlantınızı denetleyin. İlk başlatma Linux çekirdeğini indirir.               |
| **The sandbox image is missing** | Uygulamanın tam bir derlemesini kurun.                                            |
| **Install a coding CLI**         | Claude Code veya Codex yükleyin.                                                  |
| **Update your coding CLI**       | CLI'ı yukarıdaki en düşük sürüme güncelleyin.                                     |
| **Sign in to your CLI**          | Terminal'de CLI'a giriş yapın.                                                    |
| **Usage limit reached**          | Sıfırlanma zamanını bekleyin. Yeni işler sıfırlamadan sonra yeniden başlayabilir. |

Sorunu düzelttikten sonra **Check again** düğmesine tıklayın. Günlük dosyalarını görmek için **Open logs** düğmesine tıklayın. **Usage limit reached** ekranında **Open Skynet anyway** düğmesine tıklayabilirsiniz.

## Verilerinizi Docker'dan taşıyın

Uygulamanın önceki derlemeleri veritabanını Docker'da tutuyordu. Yeni bir derlemenin ilk açılışında uygulama bu verileri bir kez kopyalar. Docker'daki verileri değiştirmez.

- Docker çalışıyorsa ve önceki veritabanınızı içeriyorsa, uygulama verileri yeni veritabanına kopyalar.
- Docker durmuşsa veya kurulu değilse, uygulama bir bildirim gösterir. Verileri kopyalamak için Docker Desktop'ı başlatın, ardından **Try again** düğmesine tıklayın. Boş bir veritabanıyla başlamak için Docker'ı durmuş bırakın ve **Try again** düğmesine tıklayın.
- Kopyalama başarısız olursa sorunu düzeltin ve **Try again** düğmesine tıklayın. Ya da **Start without old data** düğmesine tıklayın. Eski veriler Docker'da kalır.

Boş bir veritabanıyla başladıysanız, daha sonra Docker çalışırken yapılan bir açılış **Choose your database** ekranını gösterir:

- **Keep the current database** şu anda kullandığınız veritabanını tutar.
- **Replace with the earlier data** onu Docker'daki verilerle değiştirir.

Değiştirmeden önce uygulama, geçerli veritabanının bir yedeğini `~/Library/Application Support/Skynet` içindeki `backups/` klasörüne kaydeder. Değiştirme başarısız olursa uygulama yedeği geri yükler. Uygulama değiştirme sırasında durursa, sonraki açılış yedeği geri yükler.

> [!NOTE]
> Kopyalamadan sonra eski verileri `docker volume rm skynet-local-pgdata` ile kaldırabilirsiniz. Ardından Docker Desktop'ı kaldırabilirsiniz.

## Yerel çalıştırmalar

Yerel çalıştırmalarda optimizasyon modeli kendi sağlayıcı anahtarınızı kullanır. Model menüsü, kaydettiğiniz ve doğrulanmış anahtarların modellerini gösterir. Bütçe notu şöyle der: "Model çağrılarını sağlayıcı anahtarınız öder. CLI planınızdaki kodlama ajanı o planı kullanır. Skynet hiçbir ücret almaz." Doğrulanmış anahtar yoksa menü boştur ve ipucu şöyle der: "Model seçmek için bir sağlayıcı anahtarı ekleyin. Anahtarınız öder; Skynet hiçbir ücret almaz." Anahtar eklemek için ipucunun yanındaki anahtar düğmesini seçin (**Anahtarları yönet**).

Uygulamadaki CLI adları **Claude Code** ve **Codex**'tir.

> [!NOTE]
> Uygulama, başlattığı işlemlerin ortamından API anahtarlarını kaldırır. Bu yüzden CLI bir API anahtarını değil, aboneliğinizi kullanır.

### Önericiyi CLI'ınızda çalıştırın

**Önericiyi kendi CLI'ımda çalıştır** ayarı, önerici ajanın nerede çalışacağını belirler. Seçenekler **Ajan motoru (varsayılan)** ve **Kapalı (yalıtılmış önerici)** seçenekleridir.

**Önerici erişimi**, CLI'ın nelere erişebileceğini belirler:

- **Yalnızca çalışma alanı** varsayılandır. Her CLI'ın kendi sandbox'ına dayanır.
- **Tam erişim**, CLI'ı kullanıcı ayrıcalıklarınızla çalıştırır.

> [!WARNING]
> **Tam erişim** ile CLI, sizin erişebildiğiniz her dosyayı okuyabilir, değiştirebilir ve silebilir, ayrıca ağa erişebilir. Claude'un acceptEdits modu, **Yalnızca çalışma alanı** seçiliyken bile ağı yalıtmaz.

## Skynet hesabınıza bağlayın

Uygulamayı kullanmak için bir Skynet hesabına ihtiyacınız var. Oturum açtığınızda uygulama bu Mac'i hesabınıza bağlar.

### Bu Mac'te oturum açın

1. **Get started** düğmesine tıklayın.
2. **Sign in to Skynet** adımında **Continue with Google** veya **Continue with GitHub** düğmesine tıklayın. Varsayılan tarayıcınız açılır. Orada oturum açın, sonra **Mac uygulamasına devam et** düğmesine tıklayın. Tarayıcı sizi uygulamaya geri döndürür.
3. Ya da e-posta adresinizi yazın ve **Continue with email** düğmesine tıklayın. Skynet'in size gönderdiği kodu yazın ve **Verify code** düğmesine tıklayın. Hesabınız bir kimlik doğrulama uygulaması kullanıyorsa onun kodunu da yazın.

Oturum açma başarısız olursa uygulama hatayı gösterir. Yeniden deneyin.

Bağlandıktan sonra Mac şunları yapabilir:

- Adınızı ve e-posta adresinizi görmek.
- Bakiyenizi görmek.
- Çalıştırmalarınızı hesabınızla eşitlemek.
- Bakiyenizden ödenen barındırılan modelleri kullanmak.
- Bağlı veri kaynaklarınızı kullanmak.
- Skynet üzerinden web'de arama yapmak ve gezinmek.

Bağlantı güvenli bir oturum açma akışı (PKCE ile OAuth) kullanır. Uygulama token'larını Mac'inizde şifreli olarak saklar. Bağlantıyı kaldırdığınızda Skynet token'ları iptal eder.

### Bağlantı limitleri

| Limit                            | Değer                                     |
| -------------------------------- | ----------------------------------------- |
| Hesap başına bağlı Mac sayısı    | 10                                        |
| Erişim token'ı ömrü              | 1 saat, ardından uygulama onu yeniler     |
| Bağlantı boşta kalma süresi      | 30 gün kullanılmama                       |
| Bağlantının en uzun ömrü         | 365 gün                                   |

Boşta kalma süresi veya en uzun ömür dolduktan sonra Mac'i yeniden bağlayın.

### Bağlantı durumu

Uygulama şu durumlardan birini gösterir: **Yerel mod**, **Bu bilgisayarda oturum açık**, **Eşitlemek için giriş yapın** veya **Oturum açık (çevrimdışı)**.

## Yerel hizmetler ve veriler

Tüm yerel hizmetler yalnızca `127.0.0.1` üzerinde dinler:

| Hizmet        | Port aralığı      |
| ------------- | ----------------- |
| API           | 48100 ile 48119   |
| Web uygulaması | 48120 ile 48139  |

Uygulama verilerini `~/Library/Application Support/Skynet` içinde tutar. `logs/` klasörü `desktop.log`, `api.log`, `frontend.log`, `migrate.log` ve `sandbox-build.log` dosyalarını içerir.

Uygulamadan çıktığınızda web uygulamasını, API'yi, Postgres'i ve tüm iş sandbox VM'lerini durdurur.

### Uygulamayı sıfırlayın

> [!WARNING]
> Bu komutlar, yerel çalıştırmalarınız ve veri kümeleriniz dahil tüm yerel verileri siler.

Önce uygulamadan çıkın. Ardından şunu çalıştırın:

```bash
/Applications/Skynet.app/Contents/Resources/container/bin/container volume delete skynet-local-pgdata
rm -rf ~/Library/Application\ Support/Skynet
find ~ -maxdepth 1 -name '.skynet-pg-*' -exec rm -rf {} +
```

## Sonraki adımlar

- [Çalıştırma gönderin](/docs/guides/submit).
- Barındırılan modeller için [faturalandırma](/docs/concepts/billing) hakkında okuyun.
- [Güvenlik](/docs/security) sayfasını okuyun.
