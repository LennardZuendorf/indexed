# Release process

Releases are cut from `main` on Tuesdays and Thursdays. The pipeline deploys to staging, waits for the smoke tests and then sends 5 percent of the traffic to the new version for 20 minutes.

There are no releases between 20 November and 2 January, the peak season freeze. Exceptions need the approval of the operations director.
