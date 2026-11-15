# Original user messages in this RepoMedic planning conversation

The following are the user's written messages **in chronological order**, transcribed from the visible conversation for fidelity. Screenshot attachments are supplied as actual PNG files in `screenshots/`. The user messages and screenshots are primary source material; subsequent implementation guidance lives in the other context files and latest v4 build specs. Minor formatting of image locations and paragraph breaks has been added; spelling is preserved.

## 1 — Why build an AI portfolio project?

> my friend is a forward deploy engineer. he said he would get me a referral at this company since they plan on posting a job at the end of the month. i would like to add a project to my resume that will demonstrate understanding of AI systems. I told him some of the projects I worked on or contributed to like a chatgpt wrapped tool, golf app, pokemon card tool etc. he suggested something more productive or work forward would be ideal. i thought of an idea which is to identify bugs in repos. this is largely expected to be a vibe coded effort. AI is not greate at finding bugs in large repos and I thought this would be a good idea. let me know your thoughts and if u have alternate suggestions.

## 2 — Friend's further requirements (three attached screenshots)

Attachments: `screenshots/friend_heatmap_messages.png`, `screenshots/friend_testing_messages.png`, `screenshots/friend_architecture.png`.

> AI can’t find bugs in large repos. Claude tested this and hid 100 bugs in a 60k or somewhat code base Claude’s best result was finding 27% of the bugs and its worst result only finding 13% of the bugs. Code bases are too large when you say simply “find any bugs” and fix them. Also, vulnerabilities there is a million different types if you can make some sort of harness basically going through the repo with sub agents scanning section by section. Because how Claude indexes code bases is by searching relevant information. However, when you want to find bugs you can’t go through the code base picking out random pieces you should be scanning it line by line.
> Try that very deterministic procedure that makes use of AI agents. THESE ARE MORE REQUIREMENTS I GOT WHILE SPEAKING TO A FRIEND, TELL ME HOW THEY DIFFER FROM YOUR PROPOSAL AND WHAT U THINK OF THEM. WE DO NOT HAVE TO AGREE WITH THESE AND IF APPROPRIATE CAN STRAY FROM THEM

## 3 — Selected direction

> I want to build the coverage-guided discovery and verification system. Help me design the technical architecture, requirements, and implementation plan.

## 4 — Wanted files and separate testing

> make a build plan and design. provide any files i may need to pass this off to an agent to help me build and explain how i should vibe code this with the goal of finishing an MVP by the weekend. the test plan/design should be seperate from my other request.

## 5 — Requested architecture diagram

> build an architecture diagram of what we plan to build

## 6 — Simplify visual diagram

> make it simple, not extra graphics

## 7 — Challenge technology choices

> whoa this is interesting an may cause for some big design changes. no need to use nice gui, sql lite or fast api or for that matter any technogloy simply because i have used it in the past. the purpose of this project is to expand my profile and show that i am fit for the forward deploy role not my just my current role. so with that in mind re condsider the entirety of the design using best ai practises right now and the technologies that would make the most sense in this project irrespective of my experience with them. this will be vibe coded so its not necessary for me to be fluent in these languages. just know i dont have any active subscriptions for services and would like this to be a simple free host. i dont want to spend money outside of my ai subscriptions.

## 8 — Choose local rather than hosted

> i dont even care about a publicaly hosted project, i think for now id even prefer just something that runs locally and i can view the dashboard when i kick things off. that makes more sense to me anyways.

## 9 — On-demand scans, functionality first

> i dont recall seeking a deterministic scheduler tool. it should run when i say it. for this mvp i dont need it to schedule anything. the mvp should showcase the core software functionality and have the core logic implemented which is the ability to rightly identify bugs. most other features really are just a nice to have add on which i do not think should be prioritized in an mvp. my goal is functionality first

## 10 — Restore heat map as core feature

> when i said i wanted to focus on functionality there are a few things that should still stay in like the heat map etc.

## 11 — Request this full-context handoff

> i want to pass this convo onto another agent now. in addition to the agent build package etc i want to give it full contect about this convo
