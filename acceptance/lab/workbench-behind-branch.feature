Feature: A workbench keeps working after the lab's branch moves on

  Scenario: A workbench restarts after its branch gets a new commit
    Given a participant's workbench is running with the lab files from its branch
    And the branch has since received a new commit
    When the participant's workbench restarts
    Then the workbench starts with the participant's existing lab files and edits
    And the workbench's startup log warns that its lab files are behind the branch

  Scenario: A restarted workbench never replaces the participant's lab files on its own
    Given a participant's workbench is behind its branch
    When the participant's workbench restarts
    Then the participant's lab files are unchanged

  Scenario: A new workbench gets the branch's newest lab files
    Given a branch that has received commits since the last release
    When David provisions their workbenches
    Then each new workbench starts with the branch's newest lab files

  Scenario: A dev cluster with one GPU still gets a working workbench
    Given a dev cluster that serves only the module 1 starting endpoint
    When David provisions their workbenches
    Then the participant's workbench starts
    And its startup waits only for the model endpoint that cluster serves
