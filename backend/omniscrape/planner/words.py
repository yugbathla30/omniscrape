"""Ordinary words and names that look like a slip of the finger to the spelling check in `text.py`.

"tablets" is one letter away from "tables" and "tickets" from "tickers", and nobody who types them means the other. These are the
words among the 45,000 most common English ones that `correct_word()` would change, without the misspellings. A word that is new
in the vocabulary can need new entries here.
"""

REAL_WORDS = frozenset(
    """
    abut academia academies accommodating addressed adios adverbs aground albus alum anise annals apples applied
    arenas argent artis asians associate associates atmos attache attaches attacked attributed audi avert band bands
    bard bards bashed basis bass basses bats beasts bellow benches bets biased biases bikers biographers blow boar
    boars boast boasts bodes bogs bookies boos booths bots brad bran branched brandi brando brandt brandy brooks
    brunch budge bunched bushes buss busses caloric capita capitalise capitalism capitalist capitan capitol carer
    carers cares caress carte carters cass castes catalogued categorised categorize cates cation cations causes
    caution cautions ceases chances changed changer changers charges chases cheated choking cites clan clans clarity
    clashes clasps classed classifier classifies classy clauses cleanse clint cloning coasts cocking coders coffers
    coking cold collecting commenters compensating compete competes completed completely complexes conceit concept
    concepts concern concerns concerto concertos cond conditioners condom condoms condon connecting cons consent
    consents constant constants contactless contend contends contexts continents continuing contradict contradicts
    contrasts contributory convection convent convert converts cooling coordinate coordinated coors coos costas cots
    counteract craters creamed create creates cremated crested crises crooks cruised cruiser cruisers crypt curate
    curse curses datasets decals decrees derailed detained developed develops difficult dimension dine dink dinners
    discussing dismount displaced displays dressed dresser duress eater emil employed entrees eternal ether even
    evens ever exchanged exchanger exchangers exclusions executes exhibiting exhibits exiting experienced expires
    fats faulty featured feds fending ferried ferris fiends fight fights filed finding findings fins firs fist fists
    flies floats floods flounder founding freelance frequent funded funder funders galley gamers genera gods gran
    headlined headliner headliners healing heaping hearing hearings heating heaving herding hiss holliday holmes
    homers homs hose hoses hospitable hostess hots hour illustrating individualism individualist infernal instruct
    instruction instructs interval intervals ions joints journalism journalist kids lasting layer layers lean
    leander leans lear learnt leavers lenders lengthy lesions lessens licence licences licensed licensee licensees
    liens lies lifting likens linens liners listens livers loaders locate locates locking logging logs longing
    looming looping loos loosing looting mach mais makers mans manufacture manufactured manufactures marches markers
    markus massage massages massing matcha matched materialism materialist maternal math meats medial median medina
    mens messaged messing mets mins misusing mobil mode modes modulus moores morse move moves multiplex multiplied
    multiplier multipliers multiplies multiply noel noticed novices nutritionist nutritious offenses officer
    officers opportunist organiser organisers organize organized organizes packaged pamper pans paris pars pasting
    pats pauper payer payers pearson persona pharmacist phoney phonograph photographed photography photon photons
    pictured pierson pilots plains planks plants pleased pleaser portals porting posed posing posited positron
    posits posses possibly posters pots potting prayers pres pressed presser pricey priming princesses processor
    processors produces profiled profiler programmed programmer programmers projectors prom proms properly
    prosperity protects quantify rafting rage rages rang rangel rangers rats readying realms reaping rearing recites
    redding regents relate relates relaxed relayed released relies rely removes renal replay replied repose repost
    reprieve reps require requires researched resents resets respectively responsive retainer retainers revenge
    reviewed richest roms roos rote rout routers salaried sampled sampler sanding sars sate savings says scales
    scape scheduled scheduler schemes scorers scrap searched searchers secretions secs seizes selections seminal
    seminaries seminary separated separately serviced serving sharpe shingle shingles shopping shores shoves side
    sill sills sine singled singlet sipping sits skipping slaying slid sliders slipping smes sneaked sock socks sons
    sore sores sourced sown sows spacex spacey spar sparse specialise specialist specks squared squires stairs
    stares starks stat statistic stats statue statues statutes staying stocky storey storeys storied stormy
    stranding strat strays structure structures stuart stud studied stuffy sturdy subtitled suction suites summarise
    summarised summarizes supplied supplies supporters swaying tablet tablets tack tacks tale tales teas telephoned
    telephony tenderness themes theseus thicker thin thins thorough threats three tickets ties tigers timers tips
    tires torus trailing trans travers tread treads triples tropic tropics trough tubular tuck tucks undated update
    updates ushers vale venus vesicles vide vila visibly vocation voters wagers wags waterhouse weigh weighs weighty
    wight wile wits worlds yearns
    """.split()  # noqa: SIM905
)
