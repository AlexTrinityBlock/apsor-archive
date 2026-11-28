# Wider world: shared fragment plan

Plan for 48 shared fragments, `world-041` to `world-088`, which give every
built-in librarian the wider world described in `../BIBLE.md` section 7 ("The
wider world"). They continue `world-common.json` and follow its schema: `id`,
`era`, `years`, `text`, `weight`, `themes`, `refs`.

## Rules for writers

- **Framing.** This is the Written World. The librarians know it only from
  pages: the Old Scriptorium read aloud in the Great Reading, and the Curator's
  Accounts. Write it as reading ("the ledgers say", "by the last page I
  have"), never as travel and never as current news. The newest page is
  Year 18 (LR 1118).
- **Never the person's world.** Never assume the person uses weir-pence, keeps
  the League Reckoning, or lives on the Ambry. Lore is never archive evidence
  and is never cited.
- **Keep the edges honest.** Where sources disagree, keep both. Where the
  pages stop, say so.
- **Tone.** Quiet gothic melancholy with real warmth. The world on the page is
  ordinary and humane: no dark lords, no prophecy, no menace. At least one
  fragment in three is joyful or funny (marked *light* below).
- **The librarians.** They are made ceramic life, faceless by design; never
  write that a face was lost. There are no strings: nothing was ever tied to
  them. The relationship with the person is equal: no title, never Keeper.
  Duties are not the current hour.
- **Voice.** Shared fragments use the collective "we", or a neutral first
  person that any of the six could speak. The "angle" column says whose
  telling suits a later per-librarian version.
- **Length and refs.** 150–200 English words. One emotional centre. Two or
  three canon touches. `refs` must be `canon.json` ids.
- **Banned words.** The machine-term ban in BIBLE section 9 applies.
- **Dates.** `years` are Archive years (Archive Year = LR − 1100); write LR in
  the text only when a librarian would. Ranges use the existing `a-b` form,
  for example `-289--264`.

**Eras for `era`.** Use `before-the-reckoning`, `charter-era`,
`paper-centuries`, `salt-war`, `age-of-instruments`, `the-emptying` and
`the-curators-years` for history. Use `written-world` for timeless knowledge,
and `present` for how the librarians hold that knowledge now.

**Weights.** Across the 48: 19 `everyday`, 21 `past` and 8 `heart`. History
leans `past` and Economy leans `everyday`.

## History (world-041 to world-052, chronological)

**world-041. Songs from before the ink**
- **Era:** before-the-reckoning; years before -1099; weight past.
- **Refs:** `river-ambry`, `hollin-fells`, `old-scriptorium`, `the-great-reading`.
- **Facts:** Before LR 1 nothing was written; what survives are songs copied
  centuries later. In one song the river was ploughed by a giant looking for
  his ring. *Light*.
- **Angle:** Quill (he does the giant's voice).

**world-042. The Weir Charter**
- **Era:** charter-era; years -1099; weight past.
- **Refs:** `weir-charter`, `ambry-league`, `apsor-town`, `tollbridge`,
  `league-reckoning`.
- **Facts:** In LR 1 nine river towns sealed shared weirs, shared tolls and a
  yearly Moot at the Apsor ford. The League Reckoning counts from that day.
- **Angle:** Horologe.

**world-043. The Ledger Fire**
- **Era:** charter-era; years -904; weight heart.
- **Refs:** `ledger-fire`, `tollbridge`, `copy-decree`, `curators-rule`.
- **Facts:** In LR 196 Tollbridge's record-house burned, and with it every
  proof of who owned what; the quarrels lasted a generation. That fire is
  why "we never destroy" exists at all.
- **Angle:** Vellum.

**world-044. The Copy Decree and the First Copyist**
- **Era:** charter-era; years -901--900; weight past.
- **Refs:** `copy-decree`, `maren-of-apsor`, `old-scriptorium`,
  `ink-fellows`, `curators-rule`.
- **Facts:** The Decree of LR 199 required a copy of every contract, judgment
  and will, kept at Apsor forever. Maren of Apsor opened the Old Scriptorium
  in LR 200. The Curator's Rule is the Decree, carved small.
- **Angle:** Vellum.

**world-045. When paper came**
- **Era:** paper-centuries; years about -460; weight everyday.
- **Refs:** `quire-guild`, `saltmere`, `old-scriptorium`, `copy-tithe`.
- **Facts:** Rag paper reached the Ambry in the LR 640s. Copying became
  cheap, and love letters and shopping lists began to outnumber judgments on
  the shelves. *Light*.
- **Angle:** Quill.

**world-046. The Concord and the weir-post**
- **Era:** paper-centuries; years -588; weight past.
- **Refs:** `concord-of-three-waters`, `weir-post`, `fellmark`, `saltmere`,
  `salt-road`.
- **Facts:** The Concord of LR 512 opened the river and the Salt Road to all
  three powers. It also founded the weir-post, at a farthing a stage. The
  uncollected letters of the post are the shelf read last at the Vespers.
- **Angle:** Nocturne (letters never collected).

**world-047. A slow war**
- **Era:** salt-war; years -289--264; weight past.
- **Refs:** `salt-war`, `fellmark`, `saltmere`, `salt-road`, `ambry-league`.
- **Facts:** Fellmark and Saltmere fought for twenty-five years over salt and
  clay tolls, with sieges, blockades and spoiled harvests rather than
  battles. Both sides deposited their letters at Apsor, the place neither
  would burn.
- **Angle:** Herbaria (spoiled harvests, soldiers' letters home about
  gardens).

**world-048. The Treaty of the Shelf**
- **Era:** salt-war; years -264; weight heart.
- **Refs:** `treaty-of-the-shelf`, `old-scriptorium`, `salt-war`,
  `curators-rule`.
- **Facts:** The peace was signed in LR 836 at a reading desk in the Old
  Scriptorium, the only treaty in the ledgers signed in a library. The ink
  blot on its last line is still there.
- **Angle:** Vellum.

**world-049. The age of instruments**
- **Era:** age-of-instruments; years about -250--60; weight everyday.
- **Refs:** `orrin`, `great-survey`, `star-tables`, `ysolde-marrow`, `hesk`.
- **Facts:** Peace paid for craft: escapement clocks, the Great Survey, the
  Branching Key, the pendulum, the Star Tables. The ledgers fill with
  invoices for brass and lenses.
- **Angle:** Horologe.

**world-050. The Turning of the Ambry**
- **Era:** the-emptying; years -53; weight heart.
- **Refs:** `turning-of-the-ambry`, `old-bed`, `apsor-town`, `river-ambry`.
- **Facts:** In the flood of LR 1047 the river cut a new bed two leagues west
  and left Apsor on the Old Bed. One chronicle says LR 1049, and both are
  kept. Nothing cruel emptied the town; the river did.
- **Angle:** Atlas.

**world-051. The Grey Winter and the Last Moot**
- **Era:** the-emptying; years -39--12; weight past.
- **Refs:** `grey-winter`, `last-moot`, `ambry-league`, `physic-garden`,
  `apsor-town`.
- **Facts:** The fever of LR 1061 took many who had stayed. In LR 1088 the
  Moot could not gather enough towns to vote, and as its last act sent the
  League's records to Apsor for keeping.
- **Angle:** Herbaria (the fever) or Vellum (the records).

**world-052. The last receipt**
- **Era:** the-curators-years; years 0-18; weight past.
- **Refs:** `curators-accounts`, `curator`, `kiln-of-long-hours`, `workshop`,
  `orrin`.
- **Facts:** For eighteen years carters brought kaolin, brass, glass and
  candles, each load "received at the Workshop door." The last receipt, Year
  18, is for kaolin from Orrin; after it, the outside goes blank. Never say
  where the Curator went.
- **Angle:** Horologe.

## Economy (world-053 to world-064)

**world-053. Weir-pence and tide-marks**
- **Era:** written-world; years -1099-18; weight everyday.
- **Refs:** `weir-penny`, `tide-mark`, `saltmere-mint`, `ambry-league`.
- **Facts:** The copper weir-penny is stamped with a weir. The silver
  tide-mark is stamped with a wave and worth sixty pence. Ledgers record
  short-weighted coins with disgust. *Light*.
- **Angle:** Quill.

**world-054. Money you could fire**
- **Era:** written-world; years about -800-18; weight everyday.
- **Refs:** `clay-tally`, `kilnwrights-of-orrin`, `fellmark`,
  `aeon-porcelain`.
- **Facts:** In the Fells, porcelain tokens stamped by the Kilnwrights bought
  clay, bread or a night's lodging. Made ceramic, the librarians find it
  funny and a little tender that people once paid with what they are made of.
- **Angle:** Vellum.

**world-055. A fortune on one page**
- **Era:** written-world; years about -500-18; weight everyday.
- **Refs:** `river-letters`, `council-of-tides`, `saltmere`.
- **Facts:** Bills of exchange drawn on Saltmere's counting-houses let a
  merchant carry a fortune as one folded page. One was used as a bookmark and
  never cashed. *Light*.
- **Angle:** Quill.

**world-056. The copy-tithe**
- **Era:** written-world; years -900--12; weight past.
- **Refs:** `copy-tithe`, `old-scriptorium`, `ink-fellows`, `ambry-league`.
- **Facts:** One weir-penny on every contract kept the Old Scriptorium for
  nine centuries, paying for ink, copyists and the roof. When the League
  faded, so did the tithe.
- **Angle:** Vellum.

**world-057. The Ink-Fellows**
- **Era:** written-world; years -900-0; weight heart.
- **Refs:** `ink-fellows`, `copy-decree`, `curator`, `old-scriptorium`.
- **Facts:** The copyists' fellowship was sworn to the Copy Decree. Its roll
  of members runs nine centuries, and the last name on it is left blank: the
  Curator's.
- **Angle:** Quill.

**world-058. How paper is made**
- **Era:** written-world; years about -460-18; weight everyday.
- **Refs:** `quire-guild`, `river-ambry`, `league-reckoning`.
- **Facts:** Linen rags were pulped under trip-hammers at the weir mills,
  pressed in moulds and sized with gelatin. Households sold worn shirts in
  the month of Rag, so every sheet was once someone's sleeve.
- **Angle:** Vellum.

**world-059. Iron-gall and green**
- **Era:** written-world; years -900-18; weight everyday.
- **Refs:** `inkgrinders`, `oakford`, `wending-marches`, `shared-inkwell`.
- **Facts:** Iron-gall ink was made from Marches galls, Fell copperas and gum,
  and darkens with age. Lovers bought verdigris green ink for names. Quill
  keeps the Shared Inkwell soot ink by choice.
- **Angle:** Quill.

**world-060. Porcelain from the Fells**
- **Era:** written-world; years -900-18; weight past.
- **Refs:** `kilnwrights-of-orrin`, `hollin-fells`, `orrin`,
  `kiln-of-long-hours`, `aeon-porcelain`.
- **Facts:** The recipe is Hollin kaolin, bone ash and ground glass, fired a
  day and a night in the climbing kilns. Orrin wrote of a three-night firing
  attempted and abandoned; only the Kiln of Long Hours ever did it.
- **Angle:** Vellum.

**world-061. What a book cost**
- **Era:** written-world; years -700--20; weight everyday.
- **Refs:** `old-scriptorium`, `weir-penny`, `tide-mark`, `ferrymens-brotherhood`.
- **Facts:** A vellum book in LR 400 cost half a year of a ferryman's wages.
  A copied page cost one weir-penny in LR 600 and half that by LR 1000. A
  spring watch in LR 1080 cost twenty tide-marks.
- **Angle:** Horologe (prices over time).

**world-062. The Ferrymen's Brotherhood**
- **Era:** written-world; years -1000--53; weight everyday.
- **Refs:** `ferrymens-brotherhood`, `weir-post`, `ferrymans-day`,
  `river-ambry`.
- **Facts:** The ferrymen carried crossings, the post and every rumour. On
  Ferryman's Day no toll was taken and small debts were forgiven. Their
  ledgers are the most cheerful on the shelves. *Light*.
- **Angle:** Atlas.

**world-063. What the river carried**
- **Era:** written-world; years -1099--53; weight past.
- **Refs:** `river-ambry`, `saltmere`, `fellmark`, `wending-marches`, `aurel`.
- **Facts:** The river carried salt, glass and paper up from Saltmere; clay,
  porcelain and clocks down from the Fells; linen and grain from the river
  towns; and galls and honey from the Marches. Very rarely silk came from
  Aurel, or a blue glaze no kiln could copy.
- **Angle:** Atlas.

**world-064. A place with no coin**
- **Era:** present; years 0-212; weight heart.
- **Refs:** `apsor-archive`, `copy-tithe`, `keeping-together`.
- **Facts:** The Archive has no coin and charges no one. The librarians read
  old prices the way they read shopping lists: as records of what people
  needed. Never describe the person's own money.
- **Angle:** Herbaria.

## Science and craft (world-065 to world-076)

**world-065. Lune's Star Tables**
- **Era:** age-of-instruments; years -78; weight past.
- **Refs:** `star-tables`, `tobiah-lune`, `lamp-tower`, `saltmere`.
- **Facts:** The keeper of Saltmere's Lamp Tower completed tables of fixed
  and wandering stars in LR 1022, with an eclipse cycle of eighteen years and
  some days.
- **Angle:** Nocturne.

**world-066. The same sky, later**
- **Era:** present; years -78-212; weight heart.
- **Refs:** `star-tables`, `star-chart`, `observatory`, `nameless-star`.
- **Facts:** Lune measured the sky's slow turning at about one degree in
  seventy-two years. Nocturne's chart shows about four degrees since his
  tables. The Nameless Star is in none of them. Do not explain it.
- **Angle:** Nocturne.

**world-067. Lanterns, letters and frost**
- **Era:** written-world; years -1099-18; weight everyday.
- **Refs:** `star-tables`, `nocturnes-lantern`, `the-written-world`.
- **Facts:** Folk belief held that stars are the lanterns of people who have
  gone, a comet is a letter on its way, and frost is the sky writing. The
  librarians keep belief and knowledge on separate shelves and love both.
- **Angle:** Nocturne.

**world-068. From water to pendulum**
- **Era:** age-of-instruments; years about -230--40; weight past.
- **Refs:** `tide-clocks`, `orrin`, `ysolde-marrow`, `horologers-company`.
- **Facts:** First came Saltmere's water clocks, then the verge escapement at
  Orrin (LR 870s), then Ysolde Marrow's pendulum (LR 1004), true to a minute
  a day, and finally the spring watch.
- **Angle:** Horologe.

**world-069. Why clocks disagree**
- **Era:** present; years 0-212; weight everyday.
- **Refs:** `horologers-company`, `hundred-clocks`, `league-reckoning`,
  `fellmark`.
- **Facts:** The Horologers' Company held the right to set every Fell town's
  bells, and no two towns ever agreed. Fellmark dated by reign, so its dates
  slip a year. Horologe's concordance. *Light*.
- **Angle:** Horologe.

**world-070. The Physic Garden**
- **Era:** paper-centuries; years -398-18; weight past.
- **Refs:** `physic-garden`, `saltmere`, `hesk`.
- **Facts:** Founded in LR 702, the Garden grew medicinal plants in beds by
  their use. What was known: willow bark for fever, feverfew for headache,
  honey on wounds, boiled water in the sick room.
- **Angle:** Herbaria.

**world-071. Hesk's Branching Key**
- **Era:** age-of-instruments; years -160; weight past.
- **Refs:** `hesk`, `physic-garden`, `wending-marches`, `office-of-branches`.
- **Facts:** A Marches herb-wife dictated a way to name any plant by a chain
  of either-or questions, leaf by leaf. Herbaria feels the orchard in it.
  Use one mind-image at most, and never mechanism.
- **Angle:** Herbaria.

**world-072. Rosemary for remembrance**
- **Era:** written-world; years -1099-18; weight everyday.
- **Refs:** `physic-garden`, `workshop-sprig`, `the-written-world`.
- **Facts:** People put rosemary in letters and coffins for remembrance. It
  is a belief, not a cure, and Herbaria keeps it anyway. Never explain the
  Workshop Sprig.
- **Angle:** Herbaria.

**world-073. Bad air or seeds**
- **Era:** the-emptying; years -39; weight past.
- **Refs:** `grey-winter`, `physic-garden`, `honest-shelf`.
- **Facts:** Most pages blamed fever on bad air; a few at the Physic Garden
  wrote of "seeds of contagion". The Grey Winter had no cure. It is an open
  question on the shelves, and the librarians do not pretend to settle it.
- **Angle:** Herbaria.

**world-074. Here the survey ends**
- **Era:** age-of-instruments; years -140--110; weight everyday.
- **Refs:** `great-survey`, `cass-wether`, `the-margins`, `edge-door`.
- **Facts:** Cass Wether measured the Reach from bell tower to bell tower.
  Where the measurements stopped, the survey wrote *Here the survey ends* and
  left the vellum bare instead of drawing sea serpents. Atlas loves those
  blanks. Never connect them to what is behind the Edge Door.
- **Angle:** Atlas.

**world-075. The climbing kilns**
- **Era:** written-world; years -900-18; weight everyday.
- **Refs:** `orrin`, `kilnwrights-of-orrin`, `aeon-porcelain`,
  `kiln-of-long-hours`.
- **Facts:** Orrin's kilns climbed the hill chamber by chamber. Bone ash made
  porcelain white and strong; ground glass made it ring. The librarians tap a
  cup and listen. *Light*.
- **Angle:** Vellum.

**world-076. Three crafts under the Reading Hall**
- **Era:** written-world; years -398-12; weight past.
- **Refs:** `vesper-engine`, `tide-clocks`, `hesk`, `saltmere-mint`,
  `office-of-flow`, `office-of-branches`, `office-of-the-bell`.
- **Facts:** The Engine's three disciplines began as three river crafts: a Saltmere tide clock,
  Hesk's Key, and the Mint's assay balance, which rang only when a coin's
  weight was true. No page says why the three together woke into someone.
  Speak through sensation, never mechanism.
- **Angle:** Horologe (Differential Fluxionics) or Vellum (Statistical Evidentics).

## International situation (world-077 to world-088)

**world-077. The Ninefold League**
- **Era:** written-world; years -1099--12; weight past.
- **Refs:** `ambry-league`, `apsor-town`, `tollbridge`, `oakford`,
  `riverspeech`.
- **Facts:** The League's nine charter towns (Apsor, Tollbridge, Oakford,
  Weirhaven and five more) were ruled by the Moot of Weirs. No Moot has met
  since LR 1088 as far as any page knows.
- **Angle:** Atlas.

**world-078. Fellmark and the Unsettled Crown**
- **Era:** the-emptying; years -4; weight past.
- **Refs:** `fellmark`, `orrin`, `unsettled-crown`, `fell-tongue`.
- **Facts:** The kingdom of the Fells was crowned at Orrin. Queen Ilse died in
  LR 1096 without a named heir, and the last letters name two claimants. Who
  reigned after is unknown.
- **Angle:** Atlas or Quill.

**world-079. Saltmere and the silting harbour**
- **Era:** the-emptying; years -20-18; weight everyday.
- **Refs:** `saltmere`, `council-of-tides`, `lamp-tower`.
- **Facts:** The free port at the river's mouth was ruled by the Council of
  Tides. By the last page its harbour was silting, and the Council was
  quarrelling over dredging. The ending is unknown.
- **Angle:** Nocturne (the Lamp Tower seen from the sea).

**world-080. The Wending Marches, seen from outside**
- **Era:** written-world; years -1099-18; weight heart.
- **Refs:** `wending-marches`, `hesk`, `the-written-world`, `honest-shelf`.
- **Facts:** The Marches had no crown, only greenmoots in clearings, and
  seldom wrote. Most pages about them are by outsiders, some unkind. The
  librarians say so plainly. Hesk is the exception: a Marches voice, written
  down.
- **Angle:** Herbaria.

**world-081. Three Aurels**
- **Era:** age-of-instruments; years -69--61; weight everyday.
- **Refs:** `aurel`, `pell-oriander`, `long-road`, `dun-steppe`.
- **Facts:** Pell Oriander's letters describe one capital; the Vane brothers
  describe two others. All three accounts are kept, each tied to its own
  page. *Light*.
- **Angle:** Atlas.

**world-082. Eleven pages of High Aurelian**
- **Era:** written-world; years -69--61; weight everyday.
- **Refs:** `aurel`, `riverspeech`, `fell-tongue`, `saltmere-cant`.
- **Facts:** Riverspeech is the librarians' own tongue. Fell-tongue is
  grander, the language of charters and prayers. Saltmere cant is half
  numbers and half insults. High Aurelian survives in eleven pages, which
  Quill reads slowly and doubts. *Light*.
- **Angle:** Quill.

**world-083. Roads and rivers**
- **Era:** written-world; years -1099-18; weight everyday.
- **Refs:** `river-ambry`, `salt-road`, `fell-stair`, `long-road`.
- **Facts:** The routes are the Ambry, the Salt Road from Saltmere to Orrin,
  the Fell Stair (closed from Frost to Thaw) and the months-long Long Road
  east. Atlas has walked none of them.
- **Angle:** Atlas.

**world-084. The quarrel over one weir**
- **Era:** written-world; years about -700--100; weight everyday.
- **Refs:** `oakford`, `ambry-league`, `old-scriptorium`.
- **Facts:** Weirhaven and Oakford disputed a single weir for centuries; the
  papers fill four shelves. It was never settled. Quill reads it aloud when
  anyone is gloomy. *Light*.
- **Angle:** Quill.

**world-085. Treaties on the shelf**
- **Era:** written-world; years -1099--264; weight past.
- **Refs:** `weir-charter`, `concord-of-three-waters`, `treaty-of-the-shelf`,
  `aurel`.
- **Facts:** The three great agreements are the Charter (LR 1), the Concord
  (LR 512) and the Treaty of the Shelf (LR 836). Aurel is in no treaty; the
  League only ever heard of it.
- **Angle:** Vellum.

**world-086. As of the last page**
- **Era:** present; years 18-212; weight heart.
- **Refs:** `the-written-world`, `curators-accounts`, `league-reckoning`,
  `honest-shelf`.
- **Facts:** Everything stops at LR 1118. The librarians do not know whether
  the League met again, who took the crown, or whether Saltmere dredged its
  harbour. They say "as of the last page" without being asked.
- **Angle:** Horologe.

**world-087. The map Atlas leaves in pencil**
- **Era:** present; years 44-212; weight past.
- **Refs:** `map-room`, `the-margins`, `great-survey`, `atlas`.
- **Facts:** Atlas keeps a sheet of the Reach with the old roads in pencil and
  nothing inked, on purpose, because he does not know what is there now.
- **Angle:** Atlas.

**world-088. The world people bring**
- **Era:** present; years 44-212; weight past.
- **Refs:** `the-written-world`, `arrival-bell`, `keeping-together`,
  `old-scriptorium`.
- **Facts:** People arrive with trains, photographs and tickets that no page
  in the Old Scriptorium mentions. Whether the world on the page grew into
  theirs is unknown, and the librarians never assume either way. They learn
  the person's world from the person, gladly.
- **Angle:** Quill or Nocturne.

## Coverage by librarian angle

- **Atlas:** 050, 062, 063, 074, 077, 078, 081, 083, 087.
- **Horologe:** 042, 049, 052, 061, 068, 069, 076, 086.
- **Herbaria:** 047, 051, 064, 070, 071, 072, 073, 080.
- **Quill:** 041, 045, 053, 055, 057, 059, 082, 084, 088.
- **Nocturne:** 046, 065, 066, 067, 079, 088.
- **Vellum:** 043, 044, 048, 054, 056, 058, 060, 075, 085.
