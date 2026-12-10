"""The permissions the API checks. Auth0 is their only source.

Define each one on the Auth0 API (Applications > APIs > this API > Permissions), bundle them into
roles (User Management > Roles) and assign roles to people. With "Enable RBAC" and "Add Permissions
in the Access Token" on for the API, an access token's `permissions` claim lists what its user may
do. A change takes effect when the user's next token is issued.
"""

# /admin: users, project roles, audit log; also sees every project's forms and every scan code
PLATFORM_ADMIN = "admin:platform"
# the bookd admin panel, the manuscript review queue, and books that are switched off or geo-blocked
BOOKD_ADMIN = "admin:bookd"
# carousel review and publishing
CAROUSELS_ADMIN = "admin:carousels"
# trackistor scraper runs, tasks and listing fixes
TRACKISTOR_ADMIN = "admin:trackistor"
