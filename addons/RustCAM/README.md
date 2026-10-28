# FreeCAM 0.3 — CAM arayüzü, Rust takım yolları

FreeCAM artık ayrı bir büyük ayar penceresi yerine CAM'in gerçek Job, Stock,
Toolbit, Tool Controller ve operasyon formlarını kullanır. Bu bir FreeCAD CAM
eklenti katmanıdır; temel CAM kaynakları değiştirilmez.

## İş akışı

1. Modeli açın/seçin, FreeCAM çalışma tezgâhına geçin ve **New Job** kullanın.
2. **Job Edit** ile CAM'in aynı Setup, Model, Stock, Tools ve Output pencerelerini
   kullanın. Şimdilik her FreeCAM Job tek bir nihai model ve tek iş koordinatı içerir.
3. **New Toolbit** ile CAM'in kendi takım düzenleyicisinde kesici oluşturun.
   Seçili bir toolbit varsa **Tool Controller** onu Job'a ekler; seçim yoksa
   varsayılan düz uçlu freze eklenir. **Add Toolbit…** ve **Toolbit Library Manager**
   CAM'in gerçek takım seçme ve kütüphane yönetme pencereleridir.
4. **Face** veya **3D Pocket** oluşturun. Operasyon Tasks panelinde düzenlenir.
   Ağaçta operasyona çift tıklamak da aynı düzenleyiciyi açar.
5. **Apply** hesaplar; **OK** gerekiyorsa hesaplayıp kapatır. **Cancel**
   uygulanmamış operasyon/Tool Controller ayarlarını geri alır. Yeni ve henüz
   hesaplanmamış bir operasyon iptal edilirse ağaçtan kaldırılır.
6. **Move Operation Up/Down** sıralamayı değiştirir. **Enable / Disable Operation**
   kapatılan operasyonu çıktıdan çıkarır.
7. **Job Edit → Output → Post Processor** bölümünde LinuxCNC veya GRBL seçin.
   **Post Process** aktif operasyonları ağaç sırasıyla tek dosyaya aktarır.

CAM'in kendi kaynaklarından yüklenen formlar:
- PageBaseGeometryEdit.ui
- PageToolControllerEdit.ui ve ToolControllerEdit.ui
- PageDepthsEdit.ui, PageHeightsEdit.ui
- PageOpPocketFullEdit.ui
- Native Job ve Toolbit Library pencereleri

Yazılar, araç ipuçları, birim/girdi kontrolleri ve çeviriler bu formlardan gelir.
Arka planda desteklenmeyen seçenekler gösterilmez; çalışmayan seçenek/komut eklenmez.
Bu nedenle mevcut özelliklerin formları CAM'inkidir; CAM'in bütün özelliklerinin
tam bir kopyası olduğu iddia edilmez.

## Desenler ve ayarlar

Face ve 3D Pocket için:
- **Pattern:** ZigZag, Offset, Line.
- **Cut Mode:** Climb / Conventional.
- **Angle:** ZigZag ve Line için gerçek tarama açısı; Offset'te kullanılmaz.
- **Step over:** CAM'deki gibi takım çapının yüzdesidir (%).
- **Start depth, Final depth, Step down, Finish step down:** çoklu derinlik ve
  ayrı son derinlik adımı.
- **Clearance / Retract:** yatay hızlı hareket yüksekliği ve dalışa yaklaşma yüksekliği.
- **Tool controller / Coolant mode:** aynı native takım/ilerleme/mil arayüzü;
  None, Flood (M8), Mist (M7).
- **Performance:** Rust işçi sayısı ve çalışma verisi bütçesi.

Face, seçilen Boundbox veya Stock dikdörtgenini işler. ZigZag satırları bağlıdır;
Line tek yönde keser ve satırlar arasında geri çekilir. Offset dikdörtgen iç içe
konturlar üretir. Açılı taramada köşe kapsamı için sınırlar takım yarıçapıyla genişletilir.

3D Pocket, seçilen nihai modelin korunacak tabanlarını ve adalarını dikkate alan
üç eksenli kaba boşaltmadır. OpenCAMLib ayrı süreçte silindirik takım temas
yüksekliklerini hesaplar; Rust katmanları ve kesme yollarını üretir. Bu bölüm saf
Rust değildir. ZigZag/Line güvenli aralıkları tarar. Offset, güvenli hücrelerin
sınırlarını ve içe doğru uzaklık bantlarını izler; adalarda ve ayrık bölgelerde
ayrı konturlar oluşturur. Bu ofsetler analitik CAD ofseti değil, örnekleme
çözünürlüğüne bağlı korumacı konturlardır.

**Radial stock to leave** 3B cepte takım zarfına eklenir. Ayrıca örnekleme ve ağ
toleransı kadar güvenlik payı nedeniyle bir miktar artık malzeme kalır.
Offset için örnekleme hem X hem Y yönünde kullanılır. Çok ince örneklemede RAM
bütçesi artırılmalı veya örnekleme aralığı büyütülmelidir.

Cut Mode, Offset kontur yönünü ve ZigZag/Line başlangıç yönünü değiştirir.
ZigZag doğası gereği iki yönde keser. Aynı XY yolunun farklı Z seviyelerinde
görünmesi derinlik pasolarıdır; gerekli derinlik katmanları kaldırılmaz.

## G-code

LinuxCNC ve GRBL genel profilleri vardır. Model koordinatları mm'dir; seçili
G54–G59 iş koordinatı tezgâhta aynı şekilde ayarlanmalıdır.

LinuxCNC çoklu takımı Tn M6 ile destekler. Aynı takımla ardışık operasyonlarda
gereksiz takım değiştirme ve mil durdurup başlatma tekrarları yazılmaz.
GRBL'de otomatik M6 yoktur; farklı takımlar ayrı Job/program olarak aktarılır.
Program sonunda güvenli geri çekilme, M5, M9 ve tek M2 bulunur.

Hesaplanmamış veya girdileri değişmiş operasyonlar dışa aktarılmaz. Model/stock
geometrisi, takım, ilerleme, derinlik, desen ve iş koordinatı kontrol edilir.
Takım yolunun sonradan değiştirilmesi de algılanır. Kaydetme/yeniden açma sonrası
kontroller korunur. G-code, belge içindeki Path verisinden üretilir; geçici ham
dosyanın kaybolması çıktıyı bozmaz. Dosya yalnızca başarılı işlem sonunda değiştirilir.

Bu profiller makineye özgü takım boyu/tutucu/bağlama doğrulaması yerine geçmez.

## Şimdilik kapsam dışında

Simülasyon eklenmedi. Profile, 2D Pocket, Helix, pürüzsüz 3B finishing,
adaptif/trokoidal işleme, çok modelli işleme ve 5 eksen henüz uygulanmadı.
Heights sayfasındaki work plane XY'dir. Çok eksenli veya dönüştürülmüş Job
koordinatları reddedilir. Şimdiki operasyonlar düz uçlu Endmill içindir.

## Kurulum

Bu çalışma alanında eklenti şu konuma kuruludur:
D:/.code/FreeCAD/.pixi/envs/default/Library/Mod/FreeCAM

FreeCAD-Baslat.cmd ile açılan derlemede Workbenches listesinden FreeCAM seçin.
Kurulumdan önce açılmış pencerelerde yeni sürüm için FreeCAD'i yeniden açın.

Hazır paket: dist/FreeCAM-0.3.0-windows-x64.zip.
ZIP'teki FreeCAM klasörünü FreeCAD kullanıcı Mod klasörüne çıkarın. Derlenmiş
engine/target/release/rustcam-engine.exe dosyasını koruyun. Native CAM modülü ve
opencamlib içeren Python ortamı gerekir. Test edilen sürüm bu deponun Pixi
FreeCAD derlemesidir; farklı FreeCAD sürümlerinde native API uyarlaması gerekebilir.

Kaynaktan motor:
~~~bat
cd engine
cargo test --offline
cargo build --release --offline
~~~
Harici Rust paketi kullanılmaz. Windows'ta Rust MSVC hedefi ve Visual Studio
C++ araçları gerekir. RUSTCAM_ENGINE ile motor yolu değiştirilebilir.

## Performans ve doğrulama

Rust işçileri süreç boyunca yaşar; sınırlı kanallar, sıralı birleştirme ve
dosyaya akış kullanılır. 3B cepte işçiler bir salt okunur yükseklik haritasını
paylaşır. OCL ve Rust aşamaları aynı anda bütün çekirdekler için yarışmaz.

RAM ayarı çalışma verisi için bütçedir; FreeCAD belgesi, Python/OCCT/OCL
çalışma zamanı ve işçi yığınları dahil toplam süreç sınırı değildir.
Offset kontur/çıktı boyutu için ek bütçe kontrolleri vardır. İlk sürümde belgeye
yüklenen yol 8 MiB / 100.000 satırla sınırlıdır; bu sınırı aşan Job hesaplaması
hazır sayılmaz ve eski yol yeni sonuç diye dışa aktarılamaz.

Sentetik motor ölçümleri tests/benchmark.py ile tekrarlanabilir.
Mevcut CAM'e karşı ölçülmüş genel bir hızlanma veya 5 eksen desteği iddia edilmez.

~~~bat
python tests/test_bridge.py -v
python tests/test_machining.py -v
python tests/test_job.py -v
~~~

tests/freecad_job_smoke.FCMacro gerçek FreeCAD içinde Job Edit, iki native takım,
CAM operasyon formları, Offset/ZigZag farkı, tekrar hesaplama, iptal, eski girdilerle
aktarmanın engellenmesi, kaydetme/yeniden açma ve G-code aktarımını doğrular.
Sonuç: tests/freecad-job-result.json.
Örnek belge: examples/FreeCAM-Job.FCStd.

Lisans: LGPL-2.1-or-later. Native FreeCAD CAM ve OpenCAMLib ayrı bağımlılıklardır.


## Compatibility

The source folder `addons/RustCAM`, Python modules, command IDs and stored document properties retain their legacy names so existing jobs and installations continue to work. The displayed project name is FreeCAM.

## Selected faces

Select horizontal planar faces before creating Face or 3D Pocket. Base Geometry stores the Face references; the native CAM worker clips all three patterns to the exact face footprints, including holes. Whole-model selection retains the previous behavior. Curved or tilted face selections are rejected explicitly. Existing operations can be restricted by selecting faces and using Base Geometry > Add. Changing this selection invalidates cached toolpaths.
