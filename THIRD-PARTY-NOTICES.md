# Cudzie časti / Third-party notices

OpenDenník je pod licenciou AGPL-3.0-or-later. Nižšie sú časti, ktoré vytvoril niekto iný. / OpenDenník is licensed under AGPL-3.0-or-later. The parts below were made by others.

## V repozitári / Included in this repository

| Časť / Part | Pôvod / Source | Podmienky / Terms |
|---|---|---|
| `app/fonts/DejaVuSans*.ttf` | [DejaVu Fonts 2.37](https://github.com/dejavu-fonts/dejavu-fonts) | Bitstream Vera a Arev, `app/fonts/LICENSE-DejaVu.txt` |
| `app/fonts/FiraSans-*.ttf`, `app/static/fonts/fira-sans-*.woff2` | [Fira Sans](https://github.com/mozilla/Fira) | SIL Open Font License 1.1, `app/fonts/OFL-FiraSans.txt`, `app/static/fonts/OFL.txt` |
| `app/data/ruz_sablona_*.json` | [Register účtovných závierok, otvorené API](https://www.registeruz.sk/cruz-public/home/api) | CC0 |
| `app/data/forms/UZMUJv14.pdf`, `UZPODv14.pdf` | vzory výkazov z opatrení MF SR ([mikro](https://www.mfsr.sk/sk/dane-cla-uctovnictvo/uctovnictvo-audit/uctovnictvo/legislativa-sr/opatrenia-oblasti-uctovnictva/uctovnictvo-podnikatelov/podvojne-uctovnictvo/uctovna-zavierka-mikro-uctovnu-jednotku/), [malé](https://www.mfsr.sk/sk/dane-cla-uctovnictvo/uctovnictvo-audit/uctovnictvo/legislativa-sr/opatrenia-oblasti-uctovnictva/uctovnictvo-podnikatelov/podvojne-uctovnictvo/uctovna-zavierka-malu-uctovnu-jednotku/)) | úradné tlačivá; text právneho predpisu nie je predmetom autorského práva ([§ 5 písm. b) zákona 185/2015](https://static.slov-lex.sk/static/SK/ZZ/2015/185/20260901.html#paragraf-5)) |
| `app/data/forms/DPPOv25.pdf`, `DPPOv26.pdf` | vzory priznania určené MF SR (MF/012187/2025-721, MF/014309/2026-721) podľa [§ 15 ods. 5 zákona 563/2009](https://static.slov-lex.sk/static/SK/ZZ/2009/563/20261219.html#paragraf-15) | úradné tlačivá |
| `app/data/xsd/*.xsd`, `tests/xsd/*.xsd` | [Finančná správa SR, podklady pre tvorcov softvéru](https://www.financnasprava.sk/sk/danovi-a-colni-specialisti/technicke-informacie/podklady-pre-tvorcov-sw/xsd-schemy); `dppo2026.xsd` z ekr.financnasprava.sk | zverejnené na použitie v účtovných programoch, bez osobitnej licencie |

Tlačivá a schémy patria svojim vydavateľom, licencia AGPL sa na ne nevzťahuje. Projekt nie je spojený s Ministerstvom financií SR ani s Finančnou správou SR. / The forms and schemas belong to their publishers and are not covered by the AGPL. This project is not affiliated with the Ministry of Finance or the Financial Administration of the Slovak Republic.

## PAY by square

Platobný QR kód sa vytvára podľa špecifikácie PAY by square Slovenskej bankovej asociácie, ktorá jej bezplatné použitie dovoľuje ([podmienky](https://www.sbaonline.sk/wp-content/uploads/2020/03/podmienky-pouzitia-pay-by-square.pdf)). Podmienky vyžadujú pri každom takom kóde logo PAY by square. Súbory `app/data/pay-by-square-print.svg` a `app/data/pay-by-square-screen.svg` sú nezmenené tvary z Logo manuálu 1.0.4; logo patrí asociácii, licencia AGPL sa naň nevzťahuje a jeho tvar, farby ani pomer strán sa nesmú meniť. / The payment QR code follows the PAY by square specification of the Slovak Banking Association, which may be used free of charge. The terms require the PAY by square logo at every such code. The two SVG files contain the unchanged shapes from the Logo manual 1.0.4; the logo belongs to the association, is not covered by the AGPL and must not be altered.

## Knižnice, ktoré sa sťahujú pri inštalácii / Libraries downloaded during installation

Nie sú súčasťou repozitára, inštalujú sa z PyPI podľa `requirements.lock`. / Not part of this repository; installed from PyPI.

| Knižnica / Library | Verzia / Version | Licencia / Licence |
|---|---|---|
| [annotated-doc](https://pypi.org/project/annotated-doc/) | 0.0.7 | MIT |
| [annotated-types](https://pypi.org/project/annotated-types/) | 0.8.0 | MIT |
| [anyio](https://pypi.org/project/anyio/) | 4.16.0 | MIT |
| [click](https://pypi.org/project/click/) | 8.5.1 | BSD-3-Clause |
| [dkimpy](https://pypi.org/project/dkimpy/) | 1.1.8 | BSD-like |
| [dnspython](https://pypi.org/project/dnspython/) | 2.9.2 | ISC |
| [et_xmlfile](https://pypi.org/project/et_xmlfile/) | 2.0.0 | MIT License |
| [fastapi](https://pypi.org/project/fastapi/) | 0.168.4 | MIT |
| [fonttools](https://pypi.org/project/fonttools/) | 4.69.1 | MIT |
| [fpdf2](https://pypi.org/project/fpdf2/) | 2.9.0 | LGPL-3.0-only |
| [h11](https://pypi.org/project/h11/) | 0.16.0 | MIT License |
| [idna](https://pypi.org/project/idna/) | 3.22 | BSD-3-Clause |
| [openpyxl](https://pypi.org/project/openpyxl/) | 3.1.5 | MIT License |
| [opentelemetry-api](https://pypi.org/project/opentelemetry-api/) | 1.46.2 | Apache-2.0 |
| [pillow](https://pypi.org/project/pillow/) | 13.0.0 | MIT-CMU |
| [pillow_heif](https://pypi.org/project/pillow_heif/) | 1.9.0 | BSD-3-Clause |
| [pydantic](https://pypi.org/project/pydantic/) | 2.14.4 | MIT |
| [pydantic_core](https://pypi.org/project/pydantic_core/) | 2.50.5 | MIT |
| [pypdf](https://pypi.org/project/pypdf/) | 7.4.2 | BSD-3-Clause |
| [pypdfium2](https://pypi.org/project/pypdfium2/) | 5.16.0 | BSD-3-Clause, Apache-2.0, dependency licenses |
| [segno](https://pypi.org/project/segno/) | 1.6.6 | BSD License |
| [starlette](https://pypi.org/project/starlette/) | 1.11.2 | BSD-3-Clause |
| [typing-inspection](https://pypi.org/project/typing-inspection/) | 0.4.5 | MIT |
| [typing_extensions](https://pypi.org/project/typing_extensions/) | 4.16.0 | PSF-2.0 |
| [uvicorn](https://pypi.org/project/uvicorn/) | 0.58.0 | BSD-3-Clause |
