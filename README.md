# Külföldremennék.hu – KM-002 magazinpróba

A teljes helyi mentésből **429 egyedi cikk** került az új dizájnba. Ebből 423 oldal automatikusan készült, a hat korábban elkészített cikk és az Egyesült Királyság kalauza megmaradt. A címlap a nyolc legújabb cikket mutatja a megjelenés dátuma szerint.

## Helyi megtekintés

A projektmappában indítsd el a szervert.

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory site
```

Nyisd meg a [helyi címlapot](http://127.0.0.1:8000/). A szöveg, a stíluslap és a mentett képek helyben elérhetők. A YouTube-lejátszáshoz és a külső hivatkozások megnyitásához internetkapcsolat kell.

## Újragenerálás

```sh
python3 generate_site.py
```

A generátor a Python 3.9 vagy újabb verziójának standard könyvtárát használja. A `~/hq/agak/kulfoldre-mentes` mappából olvassa a `restored-teljes` és a `wayback-work/raw` mentéseket, valamint a hozzájuk tartozó helyi jegyzékeket. Másik helyi mentéshez használható a `--mentes /útvonal/a/mentéshez` kapcsoló. A futás újraépíti a `site/` mappát hálózati hozzáférés nélkül.

Egy szerkesztőségi cikkazonosítóhoz a legfrissebb használható mentésből egy oldal készül. Az olvasói történetek azonosítói külön számsort alkotnak. A videós cikkek az elsődleges rovatuk és a Videók listáján is megjelenhetnek ugyanazzal a cikklinkkel. A rovatszínek a régi `assets/db700bcd/css/main.css` menü- és cikkstílusaiból származnak.

A felület, a hat rovat és a címlapi illusztráció színei a gyökérben lévő [style.css](style.css) `:root` blokkjában szerkeszthetők. A generátor a stíluslapot bemásolja a `site/` mappába.

## GitHub Pages

A [Pages-munkafolyamat](.github/workflows/pages.yml) a repóban tárolt, előre generált `site/` mappát telepíti. A repó beállításaiban a **Settings → Pages → Source** mezőben a **GitHub Actions** lehetőséget kell kiválasztani. Ezután az **Actions** fülön kézzel indítható a **Deploy magazine to GitHub Pages** munkafolyamat. Tartalmi vagy dizájnmódosítás után a generátort helyben kell futtatni, és a friss `site/` mappát is a repóba kell tenni.

## Ellenőrzés és hiányok

| Ellenőrzött tétel | Eredmény |
| --- | ---: |
| Generált cikkoldalak a megtartott hat oldallal együtt | 429 |
| Hibás vagy üres cikkoldalak | 0 |
| Hiányzó megjelenési dátumok | 0 |
| Törött belső hivatkozások a kimenetben | 0 |
| YouTube-beágyazások | 97 |
| Egyedi YouTube-azonosítók a beágyazásokban | 95 |
| Egyedi YouTube-azonosítók a videólinkekkel együtt | 105 |
| Hiányzó képhelyek a cikkoldalakon | 1 083 |
| A mentésben hivatkozott, de el nem mentett cikkazonosítók | 41 |

A rovatlisták cikkszámai: Utazás 128, Külföldi munka 179, Tanulás 54, Videók 50, Itthon 32, Külföldre mentem 36.

A hiányzó képeknél az archív helyőrző jelenik meg. A helyi oldallal nem rendelkező régi belső hivatkozások szövege olvasható marad. A [részletes ellenőrzés](site/ellenorzes.json) felsorolja ezeket a célokat, a cikkek forrásait, az el nem mentett cikkazonosítókat és a YouTube-azonosítókat. A külső oldalak és a videók online elérhetőségét a futás nem ellenőrzi.
