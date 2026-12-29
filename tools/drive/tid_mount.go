// TID Drive uses only the native Windows mount and S3. No embedded configuration.
package main
import (
 _ "github.com/rclone/rclone/backend/local"
 _ "github.com/rclone/rclone/backend/s3"
 "github.com/rclone/rclone/cmd"
 _ "github.com/rclone/rclone/cmd/cmount"
 _ "github.com/rclone/rclone/cmd/version"
)
func main(){cmd.Main()}

