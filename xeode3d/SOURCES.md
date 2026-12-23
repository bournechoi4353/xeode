# Where the numbers come from

Sizes of bought parts are in [stock.json](xeode3d/stock.json), and each row there names its source. `xeode3d parts WORD` prints it. What no source gives is marked NOT KNOWN there, and a design can't use it without the user's own value.

This page covers what isn't in that file: materials, fasteners, tube and the choices made where sources differ.

## Materials

Strengths are the maker's, measured on test bars printed solid. Where a sheet gives two values for one thing, or two sheets differ, the lower one is used. Metals count as failed where they start to bend for good. A metal goes by the grade in its name. One whose grade isn't in this list counts as the softest of its kind, and the answer says so.

Printed layers are pulled apart, or slide along each other, and mostly both at once. The sheets only say what pull they hold. Sliding, they count as holding 0.58 times that, as an even material does (von Mises). That is an assumption. It seems to be on the safe side: in [tests of printed ABS](https://www.torontomu.ca/content/dam/frames/publications/Cole_et_al_2020.pdf) the layers held 34 N/mm2 sliding, while the plastic itself held 39 to 45 when it was pulled.

| Material | Source |
|---|---|
| PLA | [Bambu PLA Basic](https://cdn.shopify.com/s/files/1/0380/5149/files/Bambu_PLA_Basic_Technical_Data_Sheet.pdf) |
| PLA CF | [Bambu PLA-CF](https://cdn.shopify.com/s/files/1/0584/7236/6216/files/Bambu_PLA-CF_Technical_Data_Sheet_V3.pdf) |
| PLA silk | [Bambu PLA Silk](https://cdn.shopify.com/s/files/1/0584/7236/6216/files/Bambu_PLA_Silk_Dual_Color_Technical_Data_Sheet.pdf) |
| PLA wood | [Bambu PLA Wood](https://cdn.shopify.com/s/files/1/0584/7236/6216/files/Bambus_PLA_Wood_Technical_Data_Sheet_f0077fb2-f58a-4dee-bd33-6c71dd43b8da.pdf) |
| PLA Aero | [Bambu PLA Aero](https://cdn.shopify.com/s/files/1/0574/3116/2995/files/Bambu_PLA_Aero_Technical_Data_Sheet.pdf) |
| PETG | Bambu PETG Basic V2.0, from a reseller's copy, and [PETG HF](https://botland.com.pl/img/art/inne/25540_karta_produktu.pdf), whose values were only seen quoted in search results |
| PETG CF, ABS, PC | Bambu sheets V2.0, from a reseller's copies (additive-x.com) |
| ABS GF | [Bambu ABS-GF](https://www.lesimprimantes3d.fr/dl/Bambu_ABS-GF_Technical_Data_Sheet.pdf) |
| ASA | Bambu ASA V2.0, from [a reseller's copy](https://www.additive-x.com/shop/mpattachments/file/viewonline/id/612/product_id/2399), and V3.0, whose values were only seen quoted in search results |
| ASA CF | [Bambu ASA-CF](https://www.lesimprimantes3d.fr/dl/Bambus_ASA-CF_Technical_Data_Sheet.pdf) |
| PA (nylon) | [Polymaker CoPA](https://polymaker.com/wp-content/uploads/lana-downloads/TDS_Polymaker_PolyMide-CoPA_V5.5_2026-01-06_EN.pdf), damp as in a room |
| PA CF | [Bambu PAHT-CF](https://uwaterloo.ca/rapid-prototyping-centre/sites/default/files/uploads/documents/bambu_paht-cf_technical_data_sheet_v2.pdf), dry |
| PA, sintered | [Sculpteo PA12](https://info.sculpteo.com/hubfs/Material%20documentation/Nylon%20PA12/TDS%20SLS%20PA12%20Generic%20Sculpteo.pdf) |
| TPU | [Bambu TPU 95A](https://cdn.shopify.com/s/files/1/0645/5876/0155/files/Bambu_TPU_95A_Technical_Data_Sheet.pdf) |
| Resin | [Formlabs Tough 2000 V2](https://formlabs-media.formlabs.com/datasheets/25011072-TDS-ENUS-0.pdf), cured |
| Aluminium 6061-T6 | [Protolabs](https://www.protolabs.com/media/h54d0gnp/2026-026-cnc-material-data-sheet_aluminum-6061-t651_t6.pdf); the 240 MPa minimum yield was only seen quoted |
| Aluminium 6063-T5 and T6, 6005-T5 | [Aluminum Association, table 11.1](https://www.aluminum.org/sites/default/files/2022-12/Table_11.1.pdf), the least for profiles: 16, 25 and 35 ksi |
| Aluminium 6105-T5 | 241 MPa on [a listing of 80/20's profiles](https://www.steinerelectric.com/Catalog/80-20-T-Slotted-Framing-And-Components/T-Slotted-Profiles/Metric-T-Slotted-Profiles/80mm-X-80mm-T-Slotted-Profile-Eight-Open-T-Slots40-8080/80-20-40-8080-6M-80mm-X-80mm-T-SLOTTED-EXTRUSION-6M-BAR-508633), only seen quoted |
| Aluminium 6082-T6 | [Aalco](https://www.aalco.co.uk/datasheets/Aluminium-Alloy-6082-T6T651-Plate_148.ashx), the least for thick plate, only seen quoted |
| Aluminium 2024-T3 and T351 | [Smiths Metal](https://www.smithmetal.com/pdf/aluminium/2xxx/2024.pdf), 41 to 42 ksi |
| Aluminium 5052-H32 | [Austral Wright](https://www.australwright.com.au/technical-data/advice/aluminium/aluminium-alloy-5052/) |
| Aluminium 5083-H111, 1050A-H14 | Aalco, plate [of 5083](https://www.aalco.co.uk/datasheets/Aluminium-Alloy-5083-0-H111-Sheet-and-Plate_149.ashx) and sheet [of 1050A](https://www.aalco.co.uk/datasheets/Aalco-Metals-Ltd_Aluminium-Alloy-1050A-H14-Sheet_57.pdf.ashx), only seen quoted |
| Aluminium 3003-H14 | [Aircraft Spruce](https://www.aircraftspruce.com/pdf/2026Individual/Cat26041.pdf), 17 ksi, only seen quoted |
| Aluminium MIC-6 | [UPMET](https://upmet.com/products/aluminum/mic-6), only seen quoted |
| Aluminium 7075-T6 | [BIKAR](https://www.bikar.com/fileadmin/Unterlagen_BIKAR/Unterlagen_BIKAR_eng/7075-complete-en-2.pdf), plate up to 50 mm |
| Steel | S235JR, thyssenkrupp's sheet. Plain "steel" counts as this, the softest kind |
| Steel 1045 | [voestalpine](https://www.voestalpine.com/highperformancemetals/australia/app/uploads/sites/265/2024/08/Datasheet-1045-2026-v1.pdf) |
| Steel 1018 | [AZoM](https://www.azom.com/article.aspx?ArticleID=9138), cold drawn |
| Steel 4130 | [Aircraft Materials](https://aircraftmaterials.com/data/alstst/4130.html), 70 ksi for normalised sheet above 4.7 mm and for drawn tube |
| Steel 4140 | [voestalpine](https://www.voestalpine.com/highperformancemetals/australia/app/uploads/sites/265/2024/08/Datasheet-4140-2026-v2.pdf), heat treated |
| Stainless 304 | [Swiss Steel 1.4301](https://www.swisssteel-group.com/content-media/documents/Data-Sheets/Stainless-Steel/Datenblatt_4301_UK.pdf) |
| Stainless 316 | [voestalpine](https://www.voestalpine.com/highperformancemetals/australia/app/uploads/sites/265/2024/08/Datasheet-316-2026-v2-1.pdf) |
| Brass CuZn39Pb3 | [CW614N rods](https://www.metalcentergroup.fi/media/qdip1k4r/cw614n_rods.pdf); [160 MPa](https://www.kippwerk.de/en/cuzn39pbz) was only seen quoted |
| Brass C36000 | [ASTM B16](https://cdn.standards.iteh.ai/samples/39766/3128b7ce1c58482695a7cb78d25930b5/ASTM-B16-B16M-05.pdf): 25 ksi up to 1 in thick, 20 ksi up to 2 in, only seen quoted |
| Bronze C93200 | [AZoM](https://www.azom.com/article.aspx?ArticleID=6294) |
| Titanium grade 2 and 1 | [LBL](https://www-eng.lbl.gov/~shuman/NEXT/MATERIALS&COMPONENTS/Pressure_vessels/CP_Titanium_Grade_2.pdf) and [SD Metals](https://www.surface-technology-germany.de/apollo/surface_technology_2022/obs/Binary/A1159570/SD-METALS_Data-Sheet_TITANIUM-GRADE-1.pdf), only seen quoted |
| Titanium Ti-6Al-4V | [voestalpine](https://www.voestalpine.com/specialtymetals/eu/app/uploads/sites/251/2026/03/Titanium-Grade-5-Ti6Al4V.pdf), and its stiffness from [Kyocera SGS](https://kyocera-sgstool.co.uk/titanium-resources/titanium-information-everything-you-need-to-know/ti-6al-4v-grade-5-titanium-alloy-data-sheet/) |
| Carbon fibre plate | Rock West Composites, solid plate, whose values were only seen quoted in search results. The page is gone by now |
| POM | [TECAFORM AH](https://ensingerplastics.com/en-sg/shapes/tecaform-ah-natural) |
| HDPE | [TECAFINE PE 300](https://ensingerplastics.com/en-sg/shapes/polyethylene-tecafine-pe-300-black) |
| Rubber | [Freudenberg 70 NBR NB702719](https://products.fst.com/medialibrary/materialdatasheets/70%20NBR%20NB702719_en.pdf); its stiffness is the pull at twice its length |
| Urethane | [Boedeker Die-Thane DT-25](https://www.boedeker.com/Portals/0/Documents/Boedeker%20Plastics%20Polyurethane%20-%20Technical%20Guide.pdf); its stiffness is the pull at twice its length |
| Acrylic | [PLEXIGLAS XT](https://www.voskunststoffen.nl/files/166151/datasheet%20plexiglas%20XT%20GS.pdf); 72 MPa was only seen quoted |
| Plywood, MDF, pine | [Wood Handbook, chapter 12](https://inspectapedia.com/structure/Wood-Handbook-12-Cai-USFPL.pdf), the weakest of each kind |

Poisson's ratios are typical values. They hardly change the results.

## Fasteners

| What | Source |
|---|---|
| Keys and their grooves | [DIN 6885-1](https://fasten.it/en/norms/norm/din_6885-1) |
| Flat heads | [ISO 10642](https://fasten.it/en/norms/norm/din_en_iso_10642) |
| M2.5 washer | [ISO 7089](https://fasten.it/en/norms/norm/din_en_iso_7089) |
| Lock nuts and other washers | shop listings for DIN 985 and ISO 7089, seen quoted in search results |
| Inch screws | tables of ASME B18.3 and B18.6.3 |

Not confirmed by a sheet: the key sizes of button heads (ISO 7380-1) and of M2 and M2.5 flat heads. They only change how a screw is drawn, not the holes made for it.

A screw goes 1.5 times its thickness into aluminium and once into steel where there is room, and at least once and 0.8 times. These are common rules of thumb, not a calculation for a load.

## Bearings and motors

The loads a bearing may carry at rest are in [stock.json](xeode3d/stock.json), each with its maker's page. `xeode3d test BEARING` compares them with yours by the usual rule, 0.6 times the sideways load plus half the load along the axis, and wants 1.5 times the load where shocks are expected, as in [SKF's catalogue](https://www.skf.com/binaries/pub12/Images/0901d196802809de-Rolling-bearings---17000_1-EN_tcm_12-121486.pdf) and [NSK's](https://www.nsk.com/content/dam/nsk/common/catalogs/ctrgPdf/bearings/e728.pdf). The most it may carry along its axis is SKF's rule for its size, not a number from the maker. For thin-section bearings the shares of the sideways load, the load along the axis and the tilting moment are added up, which is on the safe side. How long a bearing lasts isn't worked out.

A ball bearing counts as 0.68 times the weight of a solid steel ring of its size. That is within 3 % of what [NSK](https://www.nsk.com/am-en/engineering/6204zzc5-apn.html) gives for the 6204, [625](https://www.oss.nsk.com/625mc5-apn.html) and [626](https://www.oss.nsk.com/626mc3-apn.html) and [NTN](https://eshop.ntn-snr.com/en/product/608-NTN/608) for the 608, as seen quoted in search results.

Two hex bearings have no rating, because their maker states none. For FR8 bearings the rating is that of the stainless version. For the NEO motor its maker gives a stall torque of 2.6 N·m in one place and 3 N·m in another; the first is on its data sheet.

## Tube and channel

| What | Source |
|---|---|
| 2x1 and 1x1 box tube | REV drawings [REV-21-3555](https://revrobotics.com/content/docs/REV-21-3555-DR.pdf) (1/8 in wall), [REV-21-3586](https://revrobotics.com/content/docs/REV-21-3586-DR.pdf) (3/16 in), [MAX pattern](https://www.revrobotics.com/content/docs/MAXTube-2x1_MAX_Pattern-DR.pdf), and its [page on extrusion](https://docs.revrobotics.com/ion-build-system/structure/extrusion) (1/16 in). The large spline bores of the MAX pattern have no size there, so they are left out. AndyMark's [structure guide](https://docs.andymark.com/frc-build/getting-started/structure/frc-structure-standards) has the same 1/2 in grid |
| Perforated steel tube | [Unistrut Telespar](https://cdn.shopify.com/s/files/1/0614/5546/6701/files/Unistrut-TELESPAR_AND_TELESTRUT.pdf). The corner radius is worked out from the area it states |
| U-channel | goBILDA's own [STEP file](https://www.gobilda.com/content/step_files/1120-0009-0240.zip), measured. The model weighs what the maker states |

## Machine elements

Gears are involute with a 20 degree pressure angle, teeth as high as 1 module and as deep as 1.25. Bevel gears are straight.

`xeode3d test GEARS` works out two things for the tooth that carries the whole load:

- **Bending at its foot**, as a short beam (Lewis) with the outline the gear really has. The foot should hold 3.5 times a load that acts all day, as in [Shigley, chapter 14](https://highered.mheducation.com/sites/dl/free/9814595284/1054140/Budynas_Chapter_14.pdf). Where the metal under the teeth is less than 1.2 times as thick as they are high, it bends along, and the stress counts as that much higher: by AGMA 2001 (in the same chapter), and for ring gears, below 3.5 modules, by ISO 6336-3, a standard that isn't free, so that its formula couldn't be checked against it. How much metal there is gets measured on the finished part, so a keyway or an opening that was cut later counts too. For bevel gears it isn't worked out.
- **Pressure where two teeth touch** (Hertz). The limit is 1.67 times the yield strength of the softer gear. Above it, a line contact starts to bend for good below its surface ([Merwin and Johnson](https://html.mechse.illinois.edu/files/2022/03/Lect.-19-20-Contact-Mechanics-Plasticity.pdf), [Green](https://www.itzhak.green.gatech.edu/rotordynamics/Poisson_ratio_and_critical_values.pdf)).

Bevel gears are taken at the middle of their width, by their virtual teeth. It doesn't work out wear, pitting or heat, nor how long the teeth last.

Fits and clearances per process are starting points. Printers and routers differ, so a test piece decides.
