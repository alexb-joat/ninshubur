# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 Alex Bubnov
"""Invented cells of yes/no fields, with no words named by an order: ``field | label | cell``, one a line, under the answer a person would
sign (``yes``, ``no``) or under ``empty``, the traps that must stay empty."""

YES = """
permit_required | | Required
permit_required | | Compulsory
permit_required | | Mandatory.
permit_required | | Obligatory
booking_required | | Booking required
booking_required | Booking | required
helmet_mandatory | | Required
registration | Registration required? | Mandatory
helmet | Helmpflicht | Pflicht
anmeldung_erforderlich | | Erforderlich
anmeldung_erforderlich | | Anmeldung erforderlich
reservation | Réservation obligatoire | Obligatoire
reservation_requise | | Obligatoire
reserva_obligatoria | | Obligatoria
prenotazione_obbligatoria | | Obbligatoria
helm_verplicht | | Verplicht
tillstand | Tillstånd krävs | Obligatoriskt
rezerwacja_wymagana | | Wymagana
dozvola_potrebna | | Obavezno
permit | Разрешение требуется | Обязательно
booking_required | | Required, at the desk
permit_required | | Required (all year)
dogs_allowed | | Allowed
dogs_allowed | | Permitted
dogs_allowed | | Dogs allowed
dogs_allowed | | Allowed, on a lead
hunde_erlaubt | | Erlaubt
animaux_autorises | | Autorisés
perros_permitidos | | Permitidos
cani_ammessi | | Ammessi
honden_toegestaan | | Toegestaan
hund_tillatet | | Tillåtet
hunde_tilladt | | Tilladt
hund_tillatt | | Tillatt
psy_dozwolone | | Dozwolone
psi_dozvoljeni | | Dozvoljeno
dogs | Собаки разрешены | Разрешено
camping | | Permitted
dogs_welcome | | Allowed
breakfast_included | | Included
breakfast_included | | Included.
fruehstueck_inklusive | | Inklusive
petit_dejeuner_inclus | | Inclus
desayuno_incluido | | Incluido
colazione_inclusa | | Inclusa
ontbijt_inbegrepen | | Inbegrepen
frukost | Frukost ingår | Ingår
morgenmad_inkluderet | | Inkluderet
sniadanie_wliczone | | Wliczone
dorucak_ukljucen | | Uključeno
breakfast | Завтрак включён | Включено
parking | | Available
parking | | Parking available
parking | | Available (20 bays)
wifi | | Verfügbar
wifi | | Disponible
wifi | | Disponibile
wifi | | Beschikbaar
wifi | | Tillgänglig
wifi | | Tilgængelig
wifi | | Dostępne
wifi | | Dostupno
wifi | | Доступно
shower | | Included
parking | | Yes, 20 spaces
parking | | Yes (12 places)
parking | | Yes - 8 bays
parkplatz | | Ja, 40 Stellplätze
parking | | Oui, 15 places
breakfast | | Yes, until 09:00
breakfast | | Yes, from 07:30
breakfast | | Ja, bis 10:00
cafe | | Yes, 08:00–18:00
"""

NO = """
permit_required | | Not required
permit_required | | Not needed
permit_required | | Optional
permit_required | | None
booking_required | | Booking not required
booking_required | | Not necessary.
helmet | Helmpflicht | Nicht erforderlich
anmeldung_erforderlich | | Freiwillig
reservation_requise | | Facultative
reservation_requise | | Non obligatoire
reserva_obligatoria | | No es obligatorio
reserva_obligatoria | | Opcional
prenotazione_obbligatoria | | Facoltativa
helm_verplicht | | Niet verplicht
helm_verplicht | | Optioneel
tillstand | Tillstånd krävs | Inte obligatoriskt
rezerwacja_wymagana | | Nie wymagana
dozvola_potrebna | | Nije obavezno
permit | Разрешение требуется | Не требуется
permit_required | | Optional, at the desk
booking_required | | Not required (all year)
dogs_allowed | | Not allowed
dogs_allowed | | Forbidden
dogs_allowed | | Prohibited
dogs_allowed | | Dogs not allowed
dogs_allowed | | Not permitted, sorry
hunde_erlaubt | | Verboten
animaux_autorises | | Interdits
perros_permitidos | | Prohibidos
cani_ammessi | | Non ammessi
honden_toegestaan | | Verboden
hund_tillatet | | Förbjudet
hunde_tilladt | | Forbudt
psy_dozwolone | | Zabronione
psi_dozvoljeni | | Zabranjeno
dogs | Собаки разрешены | Запрещено
camping | | Forbidden
breakfast_included | | Not included
breakfast_included | | Excluded
breakfast_included | | Extra
fruehstueck_inklusive | | Nicht inbegriffen
petit_dejeuner_inclus | | Non inclus
desayuno_incluido | | No incluido
colazione_inclusa | | Non inclusa
ontbijt_inbegrepen | | Niet inbegrepen
frukost | Frukost ingår | Ingår ej
morgenmad_inkluderet | | Ikke inkluderet
sniadanie_wliczone | | Niewliczone
dorucak_ukljucen | | Nije uključeno
breakfast | Завтрак включён | Не включено
parking | | Not available
parking | | None
wifi | | Nicht verfügbar
wifi | | Non disponible
wifi | | No disponible
wifi | | Non disponibile
wifi | | Niet beschikbaar
wifi | | Inte tillgänglig
wifi | | Ikke tilgængelig
wifi | | Niedostępne
wifi | | Nije dostupno
wifi | | Недоступно
restrictions | | None
restrictions | | Keine
restrictions | | Aucune
fee | | None
parking | | No, staff only
parking | | No (residents only)
parking | | No – members only
"""

EMPTY = """
parking | | Optional
parking | | Required
parking | | Obligatory
parking | | Not required
parking | | Mandatory
breakfast | | Not included
breakfast | | Extra
breakfast | | Excluded
permit_required | | Allowed
permit_required | | Available
permit_required | | Not available
permit_required | | Included
dogs_allowed | | Required
dogs_allowed | | Optional
dogs_allowed | | Available
dogs_allowed | | Not included
breakfast_included | | Available
breakfast_included | | Optional
breakfast_included | | Not required
fee_free | | None
fee_free | | Not required
fee_free | | Included
free_entry | | Not available
free_parking | | Available
no_dogs | | Forbidden
no_dogs | | Allowed
no_dogs | | None
dogs_forbidden | | Not allowed
smoking_ban | | Allowed
sold_out | | Available
fully_booked | | Not available
closed | | None
permit_exempt | | Not required
permit_optional | | Required
step_free | | Not available
rauchverbot | | Erlaubt
entry | Free entry | Included
dogs | No dogs | Allowed
access | Sans réservation | Obligatoire
fee | | Included
deposit | | Included
deposit | | Not included
price | | Available
permit_required | | Not required on weekdays
permit_required | | Required for groups
permit_required | | Required, except for members
permit_required | | Required, but not in winter
permit_required | | Not required if you are a member
permit_required | | Required?
permit_required | | Required/Optional
permit_required | | Required or optional
permit_required | | Usually required
permit_required | | No longer required
permit_required | | Previously required
permit_required | | Not yet required
permit_required | | Required from 2027
permit_required | | A permit is required for this route.
permit_required | | See whether required
dogs_allowed | | Allowed on the terrace only
dogs_allowed | | Allowed, terrace only
dogs_allowed | | Allowed, not indoors
dogs_allowed | | Allowed: guide dogs
dogs_allowed | | Allowed (guide dogs only)
dogs_allowed | | Not allowed, except guide dogs
dogs_allowed | | Allowed on request
dogs_allowed | | Guide dogs allowed
dogs_allowed | | No dogs allowed except on leads
dogs_allowed | | Not unwelcome
dogs_allowed | | Not prohibited
dogs_allowed | | Allowed, surcharge
dogs_allowed | | Nur an der Leine erlaubt
dogs_allowed | | Autorisés sous conditions
dogs | Hunde erlaubt? | Teilweise erlaubt
breakfast_included | | Included on weekends
breakfast_included | | Included, for a fee
breakfast_included | | Included in some rates
breakfast_included | | Not included, but available
breakfast_included | | Incluido según tarifa
parking | | Available on request
parking | | Available - fully booked
parking | | Limited
parking | | Available, nearby
parking | | Available, residents
wifi | | Available, lobby
dogs_allowed | | Allowed, in the garden
dogs_allowed | | Allowed, small ones
parking | | Available, 5 € a day
parking | | Available?
parking | | Soon available
parking | | Currently not available
parking | | Coming 2028
parking | | Ask at reception
parking | | Street parking
parking | | Car park
parking | | 20
parking | | P
parking | | n/a
parking | | -
parking | | unknown
parking | | Yes, but not on Sundays
parking | | Yes, only on Sundays
parking | | Yes, residents only
parking | | Yes, 0 spaces
parking | | Yes, 2 spaces for staff
parking | | Yes, until 2019
parking | | Yes, from May
parking | | Yes, £5
parking | | Yes/No
parking | | Yes or no
parking | | No later than 5 May
parking | | No. 5
parking | | No charge
parking | | No, 3 spaces
parking | | No, only on request
parking | | No, guide dogs only
parking | | No - ask inside
booking_required | | Booking
booking_required | | No booking
booking_required | | Booking recommended
booking_required | | Recommended
booking_required | | Online
wifi | | Free
wifi | | Fast
wifi | | Nicht in allen Zimmern verfügbar
reservation_requise | | Conseillée
helm_verplicht | | Aanbevolen
permit | Разрешение требуется | Желательно
"""


def cells():
    """(field, label, cell, right answer or None) for every line."""
    for answer, table in ((True, YES), (False, NO), (None, EMPTY)):
        for line in table.strip().splitlines():
            name, label, text = (part.strip() for part in line.split("|"))
            yield name, label, text, answer
