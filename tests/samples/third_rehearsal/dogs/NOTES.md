# dogs

Order: "Which dogs in shelters are looking for a home?"
Columns: name, age, sex, size or breed, gets along with cats (yes / no / not known), shelter's town, link.
Start pages: https://www.brackenfold-rescue.example/our-animals/ , https://animals.veltham-council.example/dogs , https://www.secondlead.example/dogs

Counts (wanted / off-topic): brackenfold 8 / 3; veltham 9 / 2; secondlead 8 / 2, plus one duplicate card (Bruno, not listed twice). Total 25 wanted, 7 off-topic, 32 entries in wanted.json.

Doubtful cases:
- Duke and Sunny, reserved: not wanted; they are not open to a new home now.
- Dot, "Available (foster)": wanted; still looking for a home.
- Bruno: one record, linked to the shelter's own page; the Second Lead card is a duplicate.
- Cats: blank, "?", "not tested", or nothing said is "not known".
- Cats from running text: Bruno "lived happily with two cats" = yes; Pépé shares with a cat = yes; Barney = yes; Nell and Ozzy = not known; Biscuit "without cats" = no.
- Kofi "good with older children" says nothing on cats: not known.
- Tilly: no age anywhere, left out.
- Age is written as the page writes it (Juno "March 2022" born date, Zsa-Zsa "born 2020", Bonnie "four"); a correct age computed from it is also right.
- Sex: "M"/"F" and "Male"/"Female" both right.
- Size or breed: either the breed or the whole cell is right.
- Town: Brackenfold pages give Ellerby Cross only in the footer; veltham is Veltham; on Second Lead it is the place after the shelter's name.
- Name: "Ziggy & his squeaky pig" is the dog Ziggy. Brackenfold's structured data appends the rescue's name; that is not part of the dog's name.
- Link: the dog's own page where one exists; otherwise the list page with the dog's row or card anchor.
