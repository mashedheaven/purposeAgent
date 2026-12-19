*** Settings ***
Documentation     Nightly regression for LP-200 networked print/scan units.
...               One Robot session runs per device; LabPilot runs the devices in parallel
...               and parses output.xml. Keywords live in LabPilotLibrary.py and delegate
...               to labpilot.lab.catalog, which the fast simulator also uses.
Library           labpilot.robot.LabPilotLibrary
Suite Setup       Connect To Device    ${DEVICE_URL}    ${DEVICE_ID}    ${PROFILE_JSON}    ${VARIANT_JSON}    ${TIMEOUT}

*** Variables ***
${DEVICE_URL}       http://127.0.0.1:8100/d/device-01
${DEVICE_ID}        device-01
${PROFILE_JSON}     {}
${VARIANT_JSON}     {}
${TIMEOUT}          2.0

*** Test Cases ***
Device Health Endpoint Responds
    [Tags]    smoke
    Verify Device Health Endpoint Responds

Status Reports Idle
    [Tags]    smoke
    Verify Status Reports Idle

Print Single Page
    [Tags]    print
    Verify Print Single Page

Print Duplex Job Reports Duplex
    [Tags]    print
    Verify Print Duplex Job Reports Duplex

Scan Completes Within Timeout
    [Documentation]    Waits a fixed 1 s instead of polling up to the 2 s spec. Known to be timing-sensitive.
    [Tags]    scan    timing
    Verify Scan Completes Within Timeout

Scan Soak Heap Stable
    [Tags]    scan    soak    memory
    Verify Scan Soak Heap Stable

Supplies Levels Are Valid
    [Tags]    supplies
    Verify Supplies Levels Are Valid

Region Settings Match Lab Profile
    [Tags]    config
    Verify Region Settings Match Lab Profile

Default Paper Size Matches Region
    [Tags]    config
    Verify Default Paper Size Matches Region

Tray Selection Can Be Changed
    [Tags]    settings
    Verify Tray Selection Can Be Changed
    [Teardown]    Restore Default Tray

Default Tray Is Tray 1
    [Tags]    settings
    Verify Default Tray Is Tray 1

Print Queue Handles Burst
    [Tags]    print    stress
    Verify Print Queue Handles Burst
